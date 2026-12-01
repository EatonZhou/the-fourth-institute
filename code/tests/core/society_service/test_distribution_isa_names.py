"""Portable current definitions use the installed ISA without rewriting history.

:module: operations.deployment
:design: decision_898b8911a2ff
:profiles: local.fixture
:risk: no-external-side-effects
"""
from tests.support.family_test_support import set_test_members
from copy import deepcopy
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from management_portal.distribution.database import DatabaseSnapshot, Table, read_snapshot
from tests.support.distribution_application_flows_test_support import distribution_target_dsn  # noqa: F401
from tests.support.lineage_primitives_test_support import ACTOR, WORK_A, WORK_B, _worker, primitive_store  # noqa: F401


def test_deferred_snapshot_never_reads_graph_or_structure(monkeypatch):
    from management_portal.society_service.lineage import release_snapshot

    source = object.__new__(DatabaseSnapshot)
    # No connection or table inventory: deferral must precede both reads.
    monkeypatch.setattr(release_snapshot, 'read_definitions',
                        lambda *_: pytest.fail('deferred graph read'))
    source._read_structure_rows = lambda *_a, **_k: pytest.fail('deferred structure read')
    assert source.current_definitions({'lineage_7983b047d221'}) == {}
    assert source.definition_rows({'lineage_7983b047d221'}) == {}


def test_definition_export_normalizes_text_and_json_without_mutating_snapshot():
    records = {
        'lineage_nodes': [{'node_id': 'effect', 'lineage_id': 'selected', 'node_type': 'effect'}],
        'lineage_components': [{'node_id': 'effect', 'config_json': {
            'script': 'PreviewPromptInjection resident_id="resident_fixture"',
            'script_draft': 'PreviewPromptInjection resident_id="reviewed"',
        }}],
        'lineage_edges': [{'edge_id': 'wire', 'lineage_id': 'selected', 'config_json': {
            'arguments': {'prompt': '先用 PreviewPromptInjection 查看注入内容。'},
            'resource_id': 'PreviewPromptInjection',
        }}],
    }
    original = deepcopy(records)
    source = object.__new__(DatabaseSnapshot)
    source.tables = {('lineage', name): Table('lineage', name,
        {key: 'jsonb' if key == 'config_json' else 'text' for key in rows[0]}, ('edge_id' if name == 'lineage_edges' else 'node_id',))
        for name, rows in records.items()}
    source._read_structure_rows = lambda name, predicates: deepcopy(records[name])
    source.current_definitions = lambda ids: {'selected': {
        'lineage_id': 'selected', 'function_blocks': [], 'program': {
            'components': [{'id': 'effect', 'kind': 'effect', 'config': deepcopy(records['lineage_components'][0]['config_json'])}],
            'wires': [{'id': 'wire', 'kind': 'route', 'source': 'timer', 'target': 'effect',
                       'config': deepcopy(records['lineage_edges'][0]['config_json'])}],
        },
    }}
    selected = []
    read_rows = source._read_structure_rows
    def checked_rows(name, predicates):
        selected.extend(value for values in predicates.values() for value in values)
        return read_rows(name, predicates)
    source._read_structure_rows = checked_rows
    result = source.definition_rows({'selected', 'lineage_7983b047d221'})
    assert 'lineage_7983b047d221' not in selected
    component = result['lineage', 'lineage_components'][0]['config_json']
    assert component['script'] == 'PreviewPromptInjection resident_id="resident_fixture"'
    assert component['script_draft'] == original['lineage_components'][0]['config_json']['script_draft']
    wire = result['lineage', 'lineage_edges'][0]['config_json']
    assert wire['arguments']['prompt'] == '先用 PreviewPromptInjection 查看注入内容。'
    assert wire['resource_id'] == 'PreviewPromptInjection'
    assert records == original


def test_definition_export_retains_family_context_and_duty_prompts():
    from management_portal.society_service.family import definition as family_definition, tasks as family_tasks

    script = "output status=unchanged"
    graph = {
        "lineage_id": "lineage_fixture",
        "program": {
            "components": [{"id": "effect_fixture", "kind": "effect", "config": {
                "script": script, "script_draft": {"source": script, "approved_sha": "keep"},
            }}],
            "wires": [{"id": "wire_fixture", "kind": "route", "source": "timer_fixture",
                       "target": "effect_fixture", "config": {"invoke_profiles": {"effect": {"arguments": {
                           "facade": {"value": "resident_facade"}, "steward": {"value": "resident_steward"},
                           "family_tasks": {"value": family_tasks.defaults("request_summary")},
                       }}}}}],
        },
        "function_blocks": [{"id": "fbi_fixture", "family": {
            "facade": "resident_facade", "router": "resident_router", "steward": "resident_steward", "members": [],
        }, "elements": [{"id": "effect_fixture", "kind": "component", "key": "summary_rollup"},
                         {"id": "wire_fixture", "kind": "wire", "key": "request_summary"}]}],
    }
    graph['function_blocks'][0]['duty'] = {'holder_id': WORK_A,
        'memory': {'level': 'turn', 'prompt': '使用 PreviewPromptInjection。'}}
    records = {
        'lineage_nodes': [{'node_id': 'effect_fixture', 'lineage_id': 'lineage_fixture', 'node_type': 'effect'},
                          {'node_id': 'fbi_fixture', 'lineage_id': 'lineage_fixture', 'node_type': 'function_block'}],
        'lineage_components': [{'node_id': 'effect_fixture', 'config_json': deepcopy(graph['program']['components'][0]['config'])}],
        'lineage_edges': [{'edge_id': 'wire_fixture', 'lineage_id': 'lineage_fixture', 'edge_type': 'route',
                          'config_json': deepcopy(graph['program']['wires'][0]['config'])}],
        'function_block_duties': [{'function_block_id': 'fbi_fixture', 'memory_prompt': '使用 PreviewPromptInjection。',
                                  'memory_level': 'turn', 'holder_id': WORK_A}],
    }
    original = deepcopy((graph, records))
    source = object.__new__(DatabaseSnapshot)
    source.tables = {('lineage', name): Table('lineage', name, {key: 'text' for key in rows[0]}, (next(iter(rows[0])),))
                     for name, rows in records.items()}
    source._read_structure_rows = lambda name, predicates: deepcopy(records[name])
    source.current_definitions = lambda ids: {'lineage_fixture': deepcopy(graph)}
    result = source.definition_rows({'lineage_fixture'})
    config = result['lineage', 'lineage_components'][0]['config_json']
    assert config['script'] == script
    assert config['script_draft'] == records['lineage_components'][0]['config_json']['script_draft']
    duty = result['lineage', 'function_block_duties'][0]
    assert duty == records['function_block_duties'][0]
    assert (graph, records) == original
    graph['function_blocks'][0]['elements'][0]['id'] = 'effect_missing'
    with pytest.raises(ValueError, match="missing_definition_membership_target"):
        source.definition_rows({'lineage_fixture'})


def test_legacy_resident_release_view_preserves_dependents_without_exporting_executor(primitive_store):
    from management_portal.society_service.lineage import aggregate, lifecycle, release_snapshot

    lifecycle.create_lineage({"title": "Owner view upgrade", "nodes": [_worker(WORK_A)], "edges": [],
                              "program": {"components": [], "wires": []}}, ACTOR)
    store = aggregate.lineage_catalog_store().state_store
    db = store.database
    schema = release_snapshot._view_schema(db.schema)
    view = sql.Identifier(schema, "lineage_resident_nodes")
    source = sql.Identifier(db.schema, "lineage_resident_nodes")
    dependent = sql.Identifier(schema, "earlier_reader")
    with db.transaction() as conn:
        assert "operator_executor_json" not in release_snapshot.STRUCTURE_COLUMNS["lineage_resident_nodes"]
        # Recreate the output shape present before ports replaced resident operators.
        conn.execute(sql.SQL("CREATE OR REPLACE VIEW {} WITH (security_invoker=true) AS "
                             "SELECT node_id, origin_seed_id, '{{}}'::jsonb AS operator_executor_json FROM {}")
                     .format(view, source))
        conn.execute(sql.SQL("CREATE VIEW {} AS SELECT operator_executor_json FROM {}").format(dependent, view))
        assert conn.execute(sql.SQL("SELECT operator_executor_json AS value FROM {} WHERE node_id=%s")
                            .format(view), (WORK_A,)).fetchone()["value"] == {}
        # No relation needs to be dropped, even while a previous SQL reader references this view.
        for _ in range(2):
            release_snapshot.install(conn, db.schema)
        definition = conn.execute("SELECT pg_get_viewdef(to_regclass(%s)) AS body",
                                  (view.as_string(conn.raw),)).fetchone()["body"]
        assert "NULL::jsonb AS operator_executor_json" in definition
        assert conn.execute(sql.SQL("SELECT operator_executor_json AS value FROM {}").format(dependent)).fetchall()
        assert conn.execute(sql.SQL("SELECT operator_executor_json AS value FROM {} WHERE node_id=%s")
                            .format(view), (WORK_A,)).fetchone()["value"] is None


def test_graph_snapshot_is_read_only_restores_search_path_and_keeps_facade_members(primitive_store, monkeypatch):
    from management_portal.society_service import state_store; from management_portal.society_service.lineage import aggregate as lineage_aggregate, lifecycle as lineage_lifecycle

    from tests.support.family_test_support import set_role
    router, steward = 'resident_cccccccccccc', 'resident_dddddddddddd'
    created = lineage_lifecycle.create_lineage({
        'title': 'Snapshot owner', 'nodes': [_worker(rid) for rid in (WORK_A, WORK_B, router, steward)], 'edges': [],
        'program': {'components': [{'id': 'effect_012345abcdef', 'kind': 'effect',
                                  'config': {'script': 'output status="ready"', 'endpoints': []}}], 'wires': []},
    }, ACTOR)
    identity = created['lineage_id']
    store = lineage_aggregate.lineage_catalog_store().state_store
    set_test_members(WORK_A, [WORK_B])
    for rid, role in ((router, 'router'), (steward, 'steward')):
        set_role(rid, family_id='fbi_aaaaaaaaaaaa', role=role)

    def forbidden(*args, **kwargs):
        raise AssertionError('export must not initialize a catalog or store')

    monkeypatch.setattr(lineage_aggregate, 'lineage_catalog_store', forbidden)
    monkeypatch.setattr(state_store.LineageDataStore, '__init__', forbidden)
    with read_snapshot() as source:
        connection = source.connection
        path = connection.execute('SHOW search_path').fetchone()['search_path']
        assert connection.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'] == 'on'
        assert connection.execute('SHOW transaction_isolation').fetchone()['transaction_isolation'] == 'repeatable read'
        before = source.current_definitions({identity})[identity]
        with pytest.raises(KeyError):
            source.current_definitions({'lineage_missing'})
        assert connection.execute('SHOW search_path').fetchone()['search_path'] == path
        result = source.definition_rows({identity})
        assert {(r['role'], r['resident_id']) for r in result['lineage', 'family_residents']} == {
            ('facade', WORK_A), ('member', WORK_B), ('router', router), ('steward', steward)}
        assert ('lineage', 'facade_members') not in result
        assert source.current_definitions({identity})[identity] == before
        assert connection.execute('SHOW search_path').fetchone()['search_path'] == path


def test_distribution_candidate_and_export_use_the_same_source_snapshot(primitive_store, monkeypatch):
    from management_common.portal.database import portal_database
    from management_portal.distribution import api
    from management_portal.resources.config import resource_database_schema
    from psycopg.types.json import Jsonb
    from management_portal.society_service.lineage import aggregate, lifecycle

    first = lifecycle.create_lineage({
        'title': 'Before', 'nodes': [], 'edges': [],
        'program': {'components': [{'id': 'effect_012345abcdef', 'kind': 'effect',
                                  'config': {'script': 'output status="before"', 'endpoints': []}}], 'wires': []},
    }, ACTOR)['lineage_id']
    other = lifecycle.create_lineage({'title': 'Unselected', 'nodes': [], 'edges': []}, ACTOR)['lineage_id']
    database = aggregate.lineage_catalog_store().state_store.database
    baseline = aggregate.lineage_catalog_store().state_store.lineage_definition(first)
    # The primitive graph fixture intercepts Resource publication. Seed its
    # persisted index separately so the candidate uses the real index and lifecycle queries.
    with portal_database(schema=resource_database_schema()).transaction() as index:
        for identity in (first, other):
            index.execute("INSERT INTO resource_index_records VALUES (%s, 'lineage', %s)",
                          (identity, Jsonb({'resource_id': identity, 'resource_type': 'lineage'})))
    read_index = DatabaseSnapshot.read_index
    payload = {'operation': 'GetLineage', 'arguments': {'lineage_id': first}}

    with pytest.raises(PermissionError, match='Login required'):
        api.dispatch('candidates', payload, '')

    def change_after_candidate_selection(self, **filters):
        found = read_index(self, **filters)
        if filters.get('resource_ids') == [first]:
            with database.transaction() as writer:
                writer.execute("UPDATE lineages SET title='After' WHERE lineage_id=%s", (first,))
                writer.execute("""UPDATE lineage_components
                    SET config_json = jsonb_set(config_json, '{script}', to_jsonb('output status="after"'::text))
                    WHERE node_id='effect_012345abcdef'""")
            frozen = self.current_definitions({first, 'lineage_7983b047d221'})
            assert set(frozen) == {first}
            assert frozen[first]['title'] == 'Before'
            assert self.definition_rows({first})['lineage', 'lineage_components'][0]['config_json']['script'] == (
                'output status="before"')
        return found

    with monkeypatch.context() as patch:
        patch.setattr(DatabaseSnapshot, 'read_index', change_after_candidate_selection)
        first_result = api.dispatch('candidates', payload, ACTOR)['lineage']
    assert first_result == baseline
    assert first_result['lineage_id'] != other
    with read_snapshot() as source:
        current = source.current_definitions({first})
        assert set(current) == {first}
        assert current[first]['title'] == 'After'
        assert current[first]['program']['components'][0]['config']['script'] == 'output status="after"'
        with pytest.raises(KeyError, match='lineage_missing'):
            source.current_definitions({first, 'lineage_missing'})


def test_release_graph_view_uses_invoker_permissions_and_rejects_write_transactions():
    from management_common.portal.database import portal_database
    from management_portal.society_service.lineage import release_snapshot

    db = portal_database(schema='lineage')
    view = release_snapshot._view_schema(db.schema)
    role = sql.Identifier('release_reader_' + uuid4().hex)
    header = sql.Identifier(view, 'lineages')
    with read_snapshot() as source:
        # All setup is rolled back with the private connection below.
        dsn = source.connection.info.dsn
    with psycopg.connect(dsn) as setup:
        try:
            setup.execute(sql.SQL("CREATE ROLE {}").format(role))
            setup.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(view), role))
            setup.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(header, role))
            setup.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match='lineages'):
                setup.execute(sql.SQL("SELECT lineage_id FROM {}").format(header)).fetchall()
        finally:
            setup.rollback()
    with (
        psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as connection,
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match='cannot update view'),
    ):
        connection.execute(sql.SQL("UPDATE {} SET title='forbidden' WHERE false").format(header))
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as connection:
        with pytest.raises(RuntimeError, match='read-only source snapshot'):
            release_snapshot.read_definitions(connection, db.schema, ['lineage_missing'])



def test_only_explicit_identity_is_deferred_and_evidence_cannot_be_mutated():
    from management_portal.society_service import isa_migration_scope as scope

    deferred = "lineage_7983b047d221"
    assert scope.is_deferred(deferred)
    for value in ("", "lineage_7983b047d220", deferred + "/file/x", " " + deferred, None):
        assert not scope.is_deferred(value)
    report = scope.deferred_report()
    assert report == [{
        "kind": "deferred_lineage", "lineage_id": deferred,
        "trigger_path_id": "trigger_path_577a645d5189",
        "reason": "explicitly_deferred_without_access",
        "source_message_id": "msg_ed8c7e62384080bc8c4dceaa1f5f9b41",
    }]
    report[0]["lineage_id"] = "forged"
    assert scope.deferred_report()[0]["lineage_id"] == deferred


def test_portable_structure_owner_rows_restore_in_empty_database(primitive_store, distribution_target_dsn):
    from management_common.portal.database import _database_schema
    from management_portal.society_service.lineage import aggregate, lifecycle, release_snapshot

    selected = lifecycle.create_lineage({
        'title': 'Selected', 'nodes': [_worker(WORK_A)], 'edges': [],
        'program': {'components': [{'id': 'effect_012345abcdef', 'kind': 'effect',
                                  'config': {'script': 'output status="ready"', 'endpoints': []}}], 'wires': []},
    }, ACTOR)['lineage_id']
    sibling = lifecycle.create_lineage({'title': 'Other', 'nodes': [_worker(WORK_B)], 'edges': []}, ACTOR)['lineage_id']
    database = aggregate.lineage_catalog_store().state_store.database
    with database.transaction() as writer:
        writer.execute("UPDATE lineages SET runtime_revision=17 WHERE lineage_id=%s", (selected,))
        writer.execute("UPDATE residents SET description='Portable description' WHERE resident_id=%s", (WORK_A,))
        writer.execute("""
            INSERT INTO resident_execution_configuration(resident_id, execution_settings_json)
            VALUES (%s, '{"mode":"portable"}') ON CONFLICT (resident_id)
            DO UPDATE SET execution_settings_json=excluded.execution_settings_json
        """, (WORK_A,))
        writer.execute("""
            INSERT INTO resident_derivations(resident_id, fork_mode, recent_rounds)
            VALUES (%s, 'copy', 7) ON CONFLICT (resident_id)
            DO UPDATE SET fork_mode=excluded.fork_mode,recent_rounds=excluded.recent_rounds
        """, (WORK_A,))
        writer.execute("""
            INSERT INTO lineage_blackboards(board_id,lineage_id,title)
            VALUES ('blackboard_012345abcdef',%s,'Outside portable structure')
        """, (selected,))

    with read_snapshot() as source:
        assert all(set(source.tables['lineage', name].columns) == set(columns)
                   for name, columns in release_snapshot.STRUCTURE_COLUMNS.items())
        rows = source.definition_rows({selected, 'lineage_7983b047d221'})
        assert set(rows) == {('lineage', name) for name in release_snapshot.STRUCTURE_COLUMNS}
        assert {row['lineage_id'] for row in rows['lineage', 'lineages']} == {selected}
        assert {row['resident_id'] for row in rows['lineage', 'residents']} == {WORK_A}
        for (_, name), values in rows.items():
            assert all(set(row) == set(release_snapshot.STRUCTURE_COLUMNS[name]) for row in values)

        workspace_ids = {row['owned_workspace_id'] for row in rows['lineage', 'residents']}
        workspace_ids.update(row['workspace_id'] for row in rows['lineage', 'resident_workspace_bindings'])
        rows['workspace', 'workspaces'] = source.rows(
            'workspace', 'workspaces', predicates={'workspace_id': workspace_ids},
        )
        source.prepare_references(rows, [])
        # The standalone fixture also packages source-side trigger DDL's
        # directory dependency, without including any rows from that schema.
        source.schemas['directory_lifecycle'] = _database_schema('directory_lifecycle')
        script = source.dump(rows)
    assert sibling not in script and WORK_B not in script
    assert 'Outside portable structure' not in script
    with psycopg.connect(distribution_target_dsn, autocommit=True) as target:
        target.execute(script)
        assert target.execute('SELECT lineage_id, runtime_revision FROM lineage.lineages').fetchall() == [(selected, 17)]
        assert target.execute('SELECT resident_id, description FROM lineage.residents').fetchall() == [
            (WORK_A, 'Portable description'),
        ]
        assert target.execute('SELECT execution_settings_json FROM lineage.resident_execution_configuration').fetchone() == (
            {'mode': 'portable'},
        )
        assert target.execute('SELECT fork_mode, recent_rounds FROM lineage.resident_derivations').fetchone() == ('copy', 7)
        assert target.execute("SELECT config_json->>'script' FROM lineage.lineage_components").fetchone() == (
            'output status="ready"',
        )
        assert target.execute('SELECT count(*) FROM lineage.lineage_blackboards').fetchone() == (0,)
        assert target.execute('SELECT count(*) FROM lineage.resident_sessions').fetchone() == (0,)
        assert target.execute("SELECT to_regnamespace('lineage_releasing')").fetchone() == (None,)
