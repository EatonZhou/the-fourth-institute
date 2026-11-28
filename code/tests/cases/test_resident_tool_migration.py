"""One-time cutover uses real PostgreSQL, Resource mutations and PAR reads."""
import json
from copy import deepcopy

import pytest

from management_common.portal_database import portal_database
from management_common.json_columns import json_value
from management_portal.society_service import resident_tool_migration as migration
from management_portal.execution import tool_migration_preflight as preflight
from management_portal.resources import tool_store
from tests.cases.test_tool_resource import service  # noqa: F401
from tests.cases.permission_test_support import permissions, Fact  # noqa: F401

RID = 'resident_111111111111'
OTHER = 'resident_222222222222'
SOURCE = 'article_111111111111'
CONNECTION = {'schema': 'tfi.mcp-connection.v1', 'protocol_version': '2025-06-18',
              'transport': {'type': 'stdio', 'command': '/usr/bin/example'}}


@pytest.fixture
def database():
    db = portal_database(schema='tool_migration_test')
    with db.transaction() as c:
        c.execute('CREATE TABLE residents(resident_id TEXT PRIMARY KEY,deleted_at TEXT)')
        c.execute('CREATE TABLE resident_execution_configuration(resident_id TEXT PRIMARY KEY,execution_settings_json JSONB NOT NULL)')
        c.execute('CREATE TABLE resident_execution_work(resident_id TEXT PRIMARY KEY,revision BIGINT,execution_id TEXT,input_message_id TEXT,event_cursor BIGINT,preparation_json JSONB,progress_json JSONB)')
    yield db
    with db.transaction() as c:
        c.execute('DROP TABLE IF EXISTS resident_tool_migration_sources,resident_execution_work,resident_execution_configuration,residents')


def save(db, rid, config, *, deleted=False):
    with db.transaction() as c:
        c.execute('INSERT INTO residents VALUES (%s,%s) ON CONFLICT(resident_id) DO UPDATE SET deleted_at=EXCLUDED.deleted_at',
                  (rid, 'deleted' if deleted else None))
        c.execute('INSERT INTO resident_execution_configuration VALUES (%s,%s) ON CONFLICT(resident_id) DO UPDATE SET execution_settings_json=EXCLUDED.execution_settings_json',
                  (rid, json.dumps({'model': 'retained', 'capability_config': config})))


def stored(db):
    with db.read_current() as c:
        return {r['resident_id']: json_value(r['execution_settings_json']) for r in c.execute('SELECT * FROM resident_execution_configuration').fetchall()}


def source(service, permissions, residents=(RID, OTHER)):
    document = deepcopy(CONNECTION)
    service._ensure_resolvers('article')
    def resolve(address, **kwargs):
        assert address == SOURCE
        return {'address': SOURCE, 'root_id': SOURCE, 'resource_type': 'article', 'target_kind': 'article',
                'record': {'resource_id': SOURCE, 'resource_type': 'article'}, 'exists': True, 'content_kind': 'json'}
    service.register_resolver('article', resolve,
        read_content=lambda resolved, **kwargs: (json.dumps(document).encode(), 'application/json', resolved), replace=True)
    permissions.place(Fact('lineage', 'lineage_111111111111', {}),
                      *(Fact('resident', rid, {'lineage': 'lineage_111111111111'}) for rid in residents),
                      Fact('article', SOURCE, {}))
    for rid in residents:
        permissions.grant(rid, SOURCE, '@viewer')
    return document


def legacy():
    from management_portal.application_tool_contracts import tool_declarations
    ref = next(iter(tool_declarations()))
    return {'schema': 'old-any-string', 'tools': [{'ref': ref}, {'ref': 'application:hatg_instruction'}],
            'mcp': [{'ref': SOURCE, 'tools': ['lookup'], 'required': True}],
            'skills': [{'ref': 'skill_111111111111'}]}


def test_group_copy_all_active_readers_single_tool_repeat_and_deleted_untouched(database, service, permissions):
    document = source(service, permissions)
    original = deepcopy(document)
    old = legacy()
    save(database, RID, old); save(database, OTHER, old)
    dead = 'resident_333333333333'; save(database, dead, old, deleted=True)
    report = migration.migrate(database, service)
    assert report['updated_residents'] == 2
    identifier = report['mcp_tools'][SOURCE]
    record = tool_store.get_tool(identifier)
    assert 'tool_key' not in record
    assert record['mount']['connection']['transport'] == CONNECTION['transport']
    after = stored(database)
    assert after[dead]['capability_config'] == old
    for rid in (RID, OTHER):
        config = after[rid]['capability_config']
        assert set(config) == {'tools', 'skills'}
        assert len(config['tools']) == 2
        assert all(item['ref'].startswith('tool_') for item in config['tools'])
        mcp = next(item for item in config['tools'] if item['ref'] == identifier)
        assert mcp['capabilities'] == ['lookup'] and mcp['required'] is True
        assert after[rid]['model'] == 'retained'
    assert document == original
    ids = {item['resource_id'] for item in tool_store.list_tools()}
    assert migration.migrate(database, service)['updated_residents'] == 0
    assert stored(database) == after
    assert {item['resource_id'] for item in tool_store.list_tools()} == ids


def test_denied_one_consumer_leaves_all_settings_and_no_mcp_tool(database, service, permissions):
    source(service, permissions, (RID,))
    permissions.place(Fact('resident', OTHER, {'lineage': 'lineage_111111111111'}))
    permissions.deny(OTHER, SOURCE)
    old = legacy(); save(database, RID, old); save(database, OTHER, old)
    before = stored(database)
    with pytest.raises(PermissionError):
        migration.migrate(database, service)
    assert stored(database) == before
    assert all(record.get('tool_key') for record in tool_store.list_tools())


def test_maintenance_entry_records_each_active_resident_privately(database, service, permissions, monkeypatch, tmp_path):
    from scripts.migrate_resident_tools import run

    source(service, permissions)
    save(database, RID, legacy())
    save(database, OTHER, {'tools': [], 'skills': []})
    owner_migrate = migration.migrate
    monkeypatch.setattr(migration, 'migrate', lambda: owner_migrate(database, service))
    receipt = tmp_path / 'migration.json'
    summary = run(receipt)
    result = json.loads(receipt.read_text())
    assert summary['updated_residents'] == 1
    assert summary['mcp_tool_count'] == 1
    assert {item['resident_id']: item['status'] for item in result['results']} == {
        RID: 'updated', OTHER: 'unchanged'}
    assert receipt.stat().st_mode & 0o777 == 0o600
    assert stored(database)[RID]['capability_config']['tools']
    assert run(tmp_path / 'retry.json')['updated_residents'] == 0


def test_final_rollback_reuses_registered_tool_and_source_change_blocks(database, service, permissions, monkeypatch):
    document = source(service, permissions)
    old = legacy(); save(database, RID, old); save(database, OTHER, old)
    before = stored(database)
    actual = migration.rewrite
    calls = 0
    def fail_second_final(settings, builtin, migrated):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise RuntimeError('simulated final write failure')
        return actual(settings, builtin, migrated)
    monkeypatch.setattr(migration, 'rewrite', fail_second_final)
    with pytest.raises(RuntimeError, match='simulated'):
        migration.migrate(database, service)
    assert stored(database) == before
    copied = next(r for r in tool_store.list_tools() if not r.get('tool_key'))
    monkeypatch.setattr(migration, 'rewrite', actual)
    document['transport']['command'] = '/usr/bin/changed'
    with pytest.raises(migration.ToolMigrationBlocked, match='source_changed_since_prepare'):
        migration.migrate(database, service)
    document['transport']['command'] = CONNECTION['transport']['command']
    assert migration.migrate(database, service)['mcp_tools'][SOURCE] == copied['resource_id']
    assert len([r for r in tool_store.list_tools() if not r.get('tool_key')]) == 1


def test_resource_commit_before_ledger_record_is_idempotent(database, service, permissions, monkeypatch):
    source(service, permissions)
    save(database, RID, legacy())
    actual = service.register
    def disconnected(*args, **kwargs):
        actual(*args, **kwargs)
        raise ConnectionError('lost registration response')
    monkeypatch.setattr(service, 'register', disconnected)
    with pytest.raises(ConnectionError):
        migration.migrate(database, service)
    existing = next(r['resource_id'] for r in tool_store.list_tools() if not r.get('tool_key'))
    monkeypatch.setattr(service, 'register', actual)
    assert migration.migrate(database, service)['mcp_tools'][SOURCE] == existing


@pytest.mark.parametrize('kind', ['application', 'mcp', 'empty', 'hatg', 'canonical_empty'])
def test_execution_preflight_requires_recoverable_canonical_config(kind):
    db = portal_database(schema='tool_preflight_test')
    config = {'tools': [], 'mcp': [], 'schema': 'old'}
    if kind == 'application': config['tools'] = [{'ref': 'application:read'}]
    if kind == 'mcp': config['mcp'] = [{'ref': SOURCE}]
    if kind == 'hatg': config['tools'] = [{'ref': 'application:hatg_instruction'}]
    if kind == 'canonical_empty': config = {'tools': [], 'skills': []}
    snapshot = json.dumps({'runtime_options': {'runtime_settings': {'capability_config': config}}})
    try:
        with db.transaction() as c:
            c.execute('CREATE TABLE executions(execution_id TEXT,status TEXT,request_json JSONB,checkpoint_json JSONB)')
            c.execute('INSERT INTO executions VALUES (%s,%s,%s,%s)', ('active', 'running', snapshot, '{}'))
            c.execute('INSERT INTO executions VALUES (%s,%s,%s,%s)', ('history', 'completed', snapshot, '{}'))
        report = preflight.check(db)
        assert report['blocked_count'] == int(kind != 'canonical_empty')
        with db.read_current() as c:
            assert c.execute('SELECT count(*) FROM executions WHERE request_json=%s::jsonb', (snapshot,)).fetchone()[0] == 2
    finally:
        with db.transaction() as c: c.execute('DROP TABLE IF EXISTS executions')


@pytest.mark.parametrize('config', [{'tools': [{'ref': 'application:read'}]}, {'tools': [], 'mcp': []}, {'tools': [{'ref': 'application:hatg_instruction'}]}])
def test_durable_job_blocks_before_any_resource_work(database, config):
    save(database, RID, config)
    with database.transaction() as c:
        c.execute('INSERT INTO resident_execution_work VALUES (%s,1,%s,%s,0,%s,%s)',
                  (RID, 'pending', 'input', json.dumps({'execution_request': {'runtime_options': {'capability_config': config}}}), '{}'))
    with pytest.raises(migration.ToolMigrationBlocked, match='inflight_legacy_selections'):
        migration.migrate(database, object())
    assert tool_store.list_tools() == []


def test_source_society_projection_refused_without_rpc():
    with pytest.raises(migration.ToolMigrationBlocked, match='source_requires_society_projection'):
        migration._payload('lineage_111111111111/program/parts/x', RID, object())


def test_later_consumer_reuses_source_identity(database, service, permissions):
    source(service, permissions)
    save(database, RID, legacy())
    identifier = migration.migrate(database, service)['mcp_tools'][SOURCE]
    save(database, OTHER, legacy())
    assert migration.migrate(database, service)['mcp_tools'][SOURCE] == identifier
    assert len([r for r in tool_store.list_tools() if not r.get('tool_key')]) == 1


def test_society_startup_defers_tool_cutover_until_release_barrier(database, service, monkeypatch):
    from types import SimpleNamespace
    from management_portal import resources
    from management_portal.society_service import server, instruction_name_migration, permission_preset_migration, system_workflow_switches
    from management_common.service_shutdown import DrainingStreamServer
    config = legacy(); config['mcp'] = []
    save(database, RID, config)
    monkeypatch.setattr(migration, '_database', lambda: database)
    monkeypatch.setattr(resources, 'get_resource_service', lambda: service)
    monkeypatch.setattr(instruction_name_migration, 'migrate', lambda: None)
    monkeypatch.setattr(permission_preset_migration, 'migrate', lambda: None)
    monkeypatch.setattr(system_workflow_switches, 'restore', lambda: None)
    started = []
    def start():
        assert stored(database)[RID]['capability_config'] == config
        started.append(True)
    instance = object.__new__(server.SocietyServiceServer)
    instance.projections_enabled = False
    instance.instruction_maintenance = SimpleNamespace(start=start)
    instance.coordinator = SimpleNamespace(start=start)
    monkeypatch.setattr(DrainingStreamServer, 'serve_forever', lambda *args: None)
    instance.serve_forever()
    assert started == [True, True]


def test_preflight_cli_does_not_initialize_society(monkeypatch, capsys):
    import sys
    from management_portal.society_service import server
    monkeypatch.setattr(sys, 'argv', ['society', '--check-tool-migration'])
    monkeypatch.setattr(migration, '_database', lambda: pytest.fail('preflight initialized Society'))
    assert server.main() == 0
    assert json.loads(capsys.readouterr().out)['blocked_count'] == 0


def test_completed_society_job_is_not_rewritten_or_blocked(database):
    snapshot = {'execution_request': {'runtime_options': {'capability_config': {'tools': [{'ref': 'application:read'}]}}}}
    with database.transaction() as c:
        c.execute('INSERT INTO resident_execution_work VALUES (%s,1,%s,%s,0,%s,%s)',
                  (RID, 'done', 'input', json.dumps(snapshot), json.dumps({'outcome': 'completed', 'submitted_at': 'then'})))
    assert migration.check(database)['blocked_count'] == 0
    with database.read_current() as c:
        assert json_value(c.execute('SELECT preparation_json FROM resident_execution_work').fetchone()[0]) == snapshot


def test_preflight_ignores_user_data_but_checks_recovery_settings():
    old = {'capability_config': {'tools': [{'ref': 'application:read'}]}}
    assert not preflight.has_legacy_selections({'metadata': {'user_payload': old}, 'messages': [old]})
    assert preflight.has_legacy_selections({'request': {'runtime_options': {'runtime_settings': old}}})
    assert preflight.has_legacy_selections({'pending_active_turn_settings': [old]})
