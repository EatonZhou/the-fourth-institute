"""Runtime inputs accept canonical formats; rejected history remains unchanged.

:design: decision_15aab18c0ab3
:importance: P1

:module: operations.runtime
"""
from management_common.runtime_configuration import configuration, using_configuration
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
from dataclasses import replace

import pytest

from management_common.json_columns import json_value
from management_portal.runtime import runtime_status
from management_portal.execution.agent_data.data_store import AgentDataStore, get_agent_data_store
from management_portal.execution.schema import install_execution_schema
from management_portal.execution.context.seed import context_seed
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.service_rpc import agent_data_schema_marker
from management_portal.society_service.state_store import LINEAGE_DATA_SCHEMA, LineageDataStore


@pytest.mark.parametrize('store,table,tag,schema', [
    ('AgentDataStore', 'agent_store_meta', 'tfi.agent-data.v19', 'agent'),
    ('LineageDataStore', 'lineage_meta', LINEAGE_DATA_SCHEMA, 'society'),
])
def test_new_marker_and_existing_alias_startup_are_distinct(store, table, tag, schema):
    """显式安装写规范标记，重复安装和普通打开均保留已有标记及行版本。"""
    initial = configuration()
    with using_configuration(replace(initial, database_namespace=initial.database_namespace + '_writer')):
        if store == 'AgentDataStore':
            open_store = AgentDataStore
            install = install_execution_schema
        else:
            from management_portal.resources.workspace.store import WorkspaceStore

            # Lineage's current foreign key targets Workspace in this namespace.
            WorkspaceStore().install()
            open_store = LineageDataStore
            install = LineageDataStore().install

        install()
        database = open_store().database

        def row(db):
            with db.readonly_snapshot() as connection:
                return dict(connection.execute(
                    f"SELECT value,xmin::text AS row_version FROM {table} WHERE key='schema'").fetchone())

        assert row(database)['value'] == tag
        for marker in (tag, 'archive.' + tag[4:], tag.rsplit('.v', 1)[0] + '.v999'):
            database.write(lambda connection: connection.execute(
                f"UPDATE {table} SET value=%s WHERE key='schema'", (marker,)))
            before = row(database)
            install()
            install()
            assert row(database) == before
            assert row(open_store().database) == before


@pytest.mark.parametrize('prefix', ['archive.', 'tfi.'])
@pytest.mark.parametrize('version', ['v18', 'v17'])
def test_runtime_status_reads_the_durable_marker_without_rewriting(prefix, version, monkeypatch):
    """状态页报告数据库可读性，同时保留标记原文。"""
    store = AgentDataStore()
    monkeypatch.setattr(runtime_status, "exchange",
                        lambda *_args, **_kwargs: agent_data_schema_marker(SimpleNamespace(agent_data=store), {}))
    marker = prefix + 'agent-data.' + version
    store.database.write(lambda connection: connection.execute(
        "UPDATE agent_store_meta SET value=%s WHERE key='schema'", (marker,)))
    def row():
        with store.database.read() as connection:
            return dict(connection.execute(
                "SELECT value,xmin::text AS row_version FROM agent_store_meta WHERE key='schema'").fetchone())
    before = row()
    try:
        result = runtime_status.portal_runtime_status()
        assert result['schema'] == 'tfi.portal-runtime-status.v1'
        assert result['agent_data'] == dict(
            expected_schema='tfi.agent-data.v19', actual_schema=marker)
        assert result['ready'] and result['ok']
        assert row() == before
    finally:
        store.database.write(lambda connection: connection.execute(
            "UPDATE agent_store_meta SET value='tfi.agent-data.v19' WHERE key='schema'"))


def execution_receipts(store, column):
    assert column in ("execution_submission", "input_accepted")
    with store.database.read() as connection:
        return [dict(row) for row in connection.execute(
            f"SELECT execution_id,{column}->'data' AS data_json,xmin::text AS row_version "
            f"FROM executions WHERE {column} IS NOT NULL ORDER BY execution_id",
        ).fetchall()]


def test_default_request_is_new_but_alias_retry_keeps_legacy_submission_receipt():
    """旧请求被拒绝且不创建回执，规范请求幂等重试保留原始身份。"""
    store = get_agent_data_store()
    queue = Scheduler(dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    current = ExecutionRequest.new(actor='test', agent_id='resident_aaaaaaaaaaaa',
        service_type='agent_session', provider='codex', operation='turn', prompt='fixture',
        metadata={'fork_context_input': {'schema': 'tfi.provider-context-seed.v1', 'segments': []},
                  'opaque': {'schema': 'archive.user-data.v1'}})
    assert current.schema == 'tfi.execution-request.v8'
    current = replace(current, schema='another-request-label', schema_version='arbitrary')
    assert ExecutionRequest.from_payload(current.to_payload()) == current
    queue.submit(current)
    assert 'schema' not in json_value(execution_receipts(store, 'execution_submission')[0]['data_json'])
    before = execution_receipts(store, 'execution_submission')
    def prepare(_):
        pytest.fail('existing execution cannot be prepared again')
    assert queue.submit(current, prepare=prepare)['execution_id'] == current.execution_id
    assert execution_receipts(store, 'execution_submission') == before
    assert queue.snapshot(current.execution_id)['request'] == current.to_payload()
    changed = deepcopy(current.metadata)
    changed['opaque']['schema'] = 'tfi.user-data.v1'
    with pytest.raises(ValueError, match='different request'):
        queue.submit(replace(current, metadata=changed), prepare=prepare)


def test_context_seed_default_changes_without_rewriting_explicit_legacy_seed():
    """缺省上下文采用规范格式，显式标签被保留且输入不被重写。"""
    seed = {'segments': [], 'prompt': 'frozen', 'opaque': {'schema': 'archive.user.v1'}}
    request = ExecutionRequest.new(actor='test', prompt='fixture', service_type='agent_session',
        provider='codex', operation='turn', metadata={'fork_context_input': seed})
    assert context_seed(request)['schema'] == 'tfi.provider-context-seed.v1'
    assert request.metadata['fork_context_input'] == seed
    old = {**seed, 'schema': 'archive.provider-context-seed.v1', 'portable_prompt': ''}
    request = replace(request, metadata={'fork_context_input': old})
    assert context_seed(request)['schema'] == old['schema']
    assert request.metadata['fork_context_input'] == old


def test_acceptance_receipt_new_tag_and_historical_reentry_preserve_original_fact():
    """后续输入保留同一 Session 的首次接收证据。"""
    store = AgentDataStore()
    ref = store.ensure_provider_session(provider='codex', backend_route_id='fixture',
        backend_session_id='thread-fixture', agent_id='resident_fixture', actor_ref='test')['provider_session_ref']
    store.bind_provider_session('fixture:binding', ref)
    def accept(execution, turn):
        store.begin_execution(execution_id=execution, agent_id='resident_fixture', actor_ref='test',
            provider='codex', started_at='2026-10-19T00:00:00Z')
        store.bind_execution_provider_session(execution, provider_session_ref=ref)
        store.record_input_acceptance(execution, agent_id='resident_fixture', provider_turn_id=turn)
    accept('execution-first', 'turn-first')
    assert 'schema' not in json_value(execution_receipts(store, 'input_accepted')[0]['data_json'])
    store.database.write(lambda c: c.execute(
        "UPDATE executions SET input_accepted=jsonb_set(input_accepted,'{data,schema}',to_jsonb(%s::text)) "
        "WHERE input_accepted IS NOT NULL", ('archive.session-input-acceptance.v1',),
    ))
    before = execution_receipts(store, 'input_accepted')
    accept('execution-later', 'turn-later')
    assert store.binding_has_accepted_input('fixture:binding', agent_id='resident_fixture')
    assert execution_receipts(store, 'input_accepted') == before


def test_transformation_reentry_keeps_historical_positions_and_receipt():
    """转换重试保留首次记录的来源位置。"""
    store = AgentDataStore()
    store.put_segment(segment_id='segment_source', segment_type='input', content='fixture',
        content_type='text/plain', created_by_actor_ref='test')
    store.append_agent_segments('resident_fixture', ['segment_source'], actor_ref='test')
    def transform():
        return store.transform_agent_segments('resident_fixture', ['segment_source'],
            segment_id='segment_result', content='reduced fixture', actor_ref='test',
            operation_id='operation-fixture', operation_type='agent_harness.transform')
    assert transform() == 'segment_result'
    before = store.context_evidence_snapshot('resident_fixture')['transformations']
    assert len(before) == 1
    positions = store.sequence_segment_ids(store.trace_sequence_id('resident_fixture'))
    assert transform() == 'segment_result'
    assert store.context_evidence_snapshot('resident_fixture')['transformations'] == before
    assert store.sequence_segment_ids(store.trace_sequence_id('resident_fixture')) == positions
