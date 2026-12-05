"""Society startup and ordinary storage access on an isolated PostgreSQL namespace."""
from dataclasses import replace
import sys
from uuid import uuid4

import psycopg
import pytest

from management_common.portal.database import portal_database
from management_common.runtime_configuration import configuration, using_configuration
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service import server, startup
from management_portal.society_service.resident_context.store import ResidentContextStore
from management_portal.society_service.service_invocation_store import ServiceInvocationStore
from management_portal.society_service.state_store import LineageDataStore


@pytest.fixture
def namespace():
    with using_configuration(replace(configuration(), database_namespace='soc_' + uuid4().hex[:12])):
        yield


def test_fresh_install_and_read_only_consumers(namespace):
    get_workspace_store().install()
    startup.install()
    startup.install()
    db = portal_database(schema='society')
    with db.read() as connection:
        retired = portal_database(schema='directory_lifecycle').schema + '.society_creation_intents'
        assert connection.execute('SELECT to_regclass(%s)', (retired,)).fetchone()[0] is None
        for schema, table in (
            ('society', 'resident_prepared_inputs'), ('resident_context', 'work_summaries'),
            ('script_runs', 'runs'),
            ('service_invocations', 'service_invocations'), ('templates', 'templates'),
            ('provider_validation', 'timeouts'), ('portal_release_events', 'publications'),
        ):
            qualified = portal_database(schema=schema).schema + '.' + table
            assert connection.execute('SELECT to_regclass(%s)', (qualified,)).fetchone()[0]
    # A read-only server session makes even conditional CREATE/ALTER fail.
    config = configuration()
    dsn = psycopg.conninfo.make_conninfo(db.dsn, options='-c default_transaction_read_only=on')
    with using_configuration(replace(config, database_url=dsn)):
        assert LineageDataStore().residents.all_residents() == []
        assert ResidentContextStore().inactive_resident_ids() == []
        assert ServiceInvocationStore().get(
            {'created_by': 'reader', 'search_id': 'absent', 'run_generation': 1}, 'knowledge') is None
    with db.transaction() as connection:
        connection.execute('DROP TABLE resident_prepared_inputs')
    with pytest.raises(psycopg.errors.UndefinedTable):
        with LineageDataStore().database.read() as connection:
            connection.execute('SELECT 1 FROM resident_prepared_inputs')


def test_main_install_failure_precedes_workers_and_listener(namespace, monkeypatch, tmp_path):
    from management_portal.society_service import startup

    def fail_install():
        raise RuntimeError("storage installation failed")

    monkeypatch.setattr(startup, "install", fail_install)
    socket = tmp_path / 'society.sock'
    monkeypatch.setattr(sys, 'argv', ['society', '--socket', str(socket)])
    monkeypatch.setattr(server, 'get_lineage_data_store', lambda: pytest.fail('business store opened'))
    monkeypatch.setattr(server, 'SocietyServiceServer', lambda *a, **kw: pytest.fail('server constructed'))
    with pytest.raises(RuntimeError, match='storage installation failed'):
        server.main()
    assert not socket.exists()
    db = portal_database(schema='society')
    with psycopg.connect(db.dsn) as connection:
        assert connection.execute('SELECT to_regnamespace(%s)', (db.schema,)).fetchone()[0] is None


def test_native_graph_and_handoff_compare_against_encoded_writes(namespace):
    from management_portal.society_service.graph import graph_storage
    from management_portal.society_service.resident.prepared_input_storage import Approval, stored_approval

    get_workspace_store().install()
    state = LineageDataStore()
    state.install()
    lineage = 'lineage_000000000001'
    edge = {
        'id': 'edge_000000000001', 'type': 'handoff', 'source': 'a', 'target': 'b',
        'config': {'labels': ['a\x00b', 'x']},
        'items': [{'item_id': 'item_a', 'transfer': {
            'mode': 'copy', 'method': 'filesystem_copy', 'parameters': {'flags': ['a', 'b']}}}],
    }
    graph = {'program': {'components': [{'id': 'a', 'kind': 'seed'}, {'id': 'b', 'kind': 'effect'}]},
             'edges': [edge]}
    with state.database.transaction() as connection:
        connection.execute('INSERT INTO lineages(lineage_id) VALUES (%s)', (lineage,))
        graph_storage.put(connection, lineage, graph)

    def versions(connection):
        return [connection.execute('SELECT xmin::text FROM ' + table).fetchone()[0]
                for table in ('lineage_edges', 'lineage_handoff_items')]

    with state.database.transaction() as connection:
        original = versions(connection)
        graph_storage.put(connection, lineage, graph)
        assert versions(connection) == original
        edge['config'] = {'labels': []}
        edge['items'][0]['transfer']['parameters']['flags'] = []
        graph_storage.put(connection, lineage, graph)
        assert all(old != new for old, new in zip(original, versions(connection)))
        assert connection.execute('SELECT config_json FROM lineage_edges').fetchone()[0] == {'labels': []}
        assert connection.execute('SELECT transfer_parameters_json FROM lineage_handoff_items').fetchone()[0] == {'flags': []}
        approval = Approval(('a', 'b'), (('permission', 'resource'),))
        for value, expected in [('null', None), (approval.stored(), approval)]:
            row = connection.execute('SELECT %s::jsonb AS approval_json', (value,)).fetchone()
            assert stored_approval(row) == expected
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        with state.database.transaction() as connection:
            connection.execute("UPDATE lineage_edges SET config_json=%s", ('{invalid}',))


def test_native_input_grant_and_nonempty_quota_override(namespace, tmp_path):
    from management_portal.society_service.resident import input_scope as resident_input_scope, storage as resident_storage

    get_workspace_store().install()
    state = LineageDataStore()
    state.install()
    rid = 'resident_000000000001'
    from management_common.state import deletions
    with portal_database(schema='resource_registry').install_schema() as c:
        deletions.initialize(c)
    workspaces = get_workspace_store()
    with workspaces.database.transaction() as c:
        c.execute(f"INSERT INTO {workspaces.table}(workspace_id,path,title,owner_id,created_at,updated_at) "
                  "VALUES (%s,%s,'fixture',%s,now(),now())", ('workspace_000000000001', str(tmp_path), rid))
    with state.database.transaction() as connection:
        connection.execute('INSERT INTO residents(resident_id,owned_workspace_id) VALUES (%s,%s)',
                           (rid, 'workspace_000000000001'))
        for document, expected in [(None, []), (' { } ', []), ('{"reserve":5}', [rid])]:
            connection.execute('UPDATE residents SET quota_reserve_override_json=%s WHERE resident_id=%s',
                               (document, rid))
            assert resident_storage.quota_override_resident_ids(connection) == expected
    grant = {'resident_id': rid, 'message_id': 'message_a', 'actor': 'user_a'}
    resident_input_scope.register(**grant, profile={'a': ['x\x00'], 'b': 2})
    resident_input_scope.register(**grant, profile={'b': 2, 'a': ['x�']})
    assert resident_input_scope.get(rid, 'message_a')['profile'] == {'a': ['x�'], 'b': 2}
    with pytest.raises(ValueError, match='immutable'):
        resident_input_scope.register(**grant, profile={'a': [], 'b': 2})
