"""Resource schemas are installed by their service before ordinary operations.

:module: resource.service
"""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest


@pytest.fixture
def database_environment(tmp_path, monkeypatch):
    from tests.cases.postgres_test_database import choose_test_database
    from tests.cases.instance_test_support import write_instance
    from management_common.postgres_database import close_all_database_pools
    from management_portal.resources.registry_store import reset_registry_store_for_tests
    dsn = choose_test_database(dict(os.environ))
    namespace = 'pytest_6f5_' + uuid4().hex[:12]
    write_instance(tmp_path)
    monkeypatch.setenv('PORTAL_DATABASE_URL', dsn)
    monkeypatch.setenv('PORTAL_DATABASE_NAMESPACE', namespace)
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(tmp_path))
    monkeypatch.delenv('PORTAL_RESOURCE_DATABASE_SCHEMA', raising=False)
    monkeypatch.setenv('PORTAL_RESOURCE_SERVICE_MODE', 'local')
    reset_registry_store_for_tests()
    yield dsn, namespace
    close_all_database_pools()
    reset_registry_store_for_tests()
    with psycopg.connect(dsn, autocommit=True) as connection:
        schemas = connection.execute('SELECT nspname FROM pg_namespace WHERE nspname LIKE %s', (namespace + '_%',)).fetchall()
        for (schema,) in schemas:
            connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def installed_schemas(environment):
    dsn, namespace = environment
    with psycopg.connect(dsn) as connection:
        return connection.execute('SELECT nspname FROM pg_namespace WHERE nspname LIKE %s ORDER BY 1', (namespace + '_%',)).fetchall()


@pytest.mark.parametrize('kind', ['registry', 'types', 'registration', 'content', 'workspace', 'index'])
def test_cold_read_never_installs_resource_schema(database_environment, kind):
    from management_portal.resources.registry_store import RegistryStore
    from management_portal.resources.resource_types import ResourceTypeStateStore
    from management_portal.resources.registration import ResourceRegistrationStore
    from management_portal.resources.content_changes import ContentChangeStore
    from management_portal.resources.workspace_store import WorkspaceStore
    from management_portal.resource_index_store import IndexStore
    reads = {
        'registry': lambda: RegistryStore().get('sample', 'object'),
        'types': lambda: ResourceTypeStateStore().rows(),
        'registration': lambda: ResourceRegistrationStore().existing('tool', {}, actor='alice', operation_id='uninstalled'),
        'content': lambda: ContentChangeStore().for_execution('execution', 'alice'),
        'workspace': lambda: WorkspaceStore().rows(['workspace_000000000001']),
        'index': lambda: IndexStore(),
    }
    assert installed_schemas(database_environment) == []
    with pytest.raises(psycopg.errors.UndefinedTable):
        reads[kind]()
    assert installed_schemas(database_environment) == []


def test_explicit_install_is_idempotent_and_registry_rollback_keeps_content(database_environment):
    from management_portal.resources.storage import install_resource_storage
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.resources.content_changes import ContentChangeStore
    install_resource_storage(install_permissions=False)
    registry = get_registry_store()
    document = {'version': 7, 'text': 'preserved 中文', 'nested': {'literal': '{"keep": "a string"}'}}
    with registry.writer('sample') as writer:
        writer.put('sample', 'object', document)
    before = registry.snapshot('sample')
    install_resource_storage(install_permissions=False)
    assert registry.snapshot('sample') == before
    with pytest.raises(RuntimeError, match='rollback'):
        with registry.writer('sample') as writer:
            writer.put('sample', 'object', {'changed': True})
            raise RuntimeError('rollback')
    assert registry.get('sample', 'object') == document
    changes = ContentChangeStore()
    change = {'change_id': 'change_1', 'before': 'original', 'after': 'new', 'nested': [document]}
    changes.append('execution', 'alice', change)
    assert changes.for_execution('execution', 'alice') == [change]
    assert changes.for_execution('execution', 'bob') == []
    assert changes.for_changes(['change_1'])[0]['change'] == change
    with registry.database.read() as connection:
        assert connection.execute("SELECT pg_typeof(document_json)::text FROM registry_documents LIMIT 1").fetchone()[0] == 'jsonb'


def test_registry_cas_and_reinstall_keep_existing_content(database_environment):
    from management_portal.resources.storage import install_resource_storage
    from management_portal.resources.registry_store import RegistryStore, get_registry_store
    from management_portal.resources.resource_types import ResourceTypeStateStore, ResourceTypeError
    install_resource_storage(install_permissions=False)
    registry = get_registry_store()
    with registry.writer('sample') as writer:
        writer.put('sample', 'object', {'preserved': True})
    before = registry.snapshot('sample')
    states = ResourceTypeStateStore()
    state = states.update('tool', True, None, 'alice')
    with pytest.raises(ResourceTypeError, match="expected version 2, current 1") as conflict:
        states.update('tool', False, state['version'] + 1, 'alice')
    assert conflict.value.code == 'instruction.version_conflict'
    assert states.rows()['tool']['enabled'] is True
    # Explicit reinstall must not mutate records, current versions or history.
    RegistryStore().install()
    assert registry.snapshot('sample') == before
    assert states.rows()['tool']['version'] == state['version']


def test_explicit_resource_startup_and_resource_only_dependency_bootstrap(database_environment):
    from management_common import directory_dependencies as deps
    from management_common.directory_cleanup_store import get_directory_cleanup_store
    from management_portal.resources.storage import install_resource_storage
    from management_portal.resources.directory_identity_lifecycle import migrate_dependencies
    from management_portal.permission_system.engine.store import Store
    install_resource_storage()
    queue = get_directory_cleanup_store()
    with queue.database.read() as connection:
        assert connection.execute(f'SELECT ready FROM {deps.schema()}.directory_dependency_state').fetchone()[0] is False
    with Store().read() as connection:
        assert connection.execute('SELECT count(*) FROM scheme_migration_history').fetchone()[0] == 0
    # This is an explicit new resource-only installation, not a silent omission
    # of an existing Society source. The coordinator supplies the empty inventory.
    with queue.database.transaction() as connection:
        migrate_dependencies(connection, identities=[])
        deps.require_ready(connection)
    install_resource_storage()
    with queue.database.read() as connection:
        deps.require_ready(connection)




def test_workspace_creation_after_explicit_startup_is_atomic_and_idempotent(database_environment, tmp_path):
    from management_portal.resources.storage import install_resource_storage
    from management_portal.resources.workspace_creation_store import WorkspaceCreationStore
    from management_portal.resources.workspace_store import get_workspace_store
    from management_common.portal_database import portal_database
    install_resource_storage()
    from management_portal.permission_system.par import PARPermissions
    PARPermissions().prepare_active([])
    from management_common.instance_manifest import current_instance
    root = current_instance().area('projects')
    target = root/'new-workspace'
    calls = []
    def initialize(stage, effects):
        calls.append('created')
        (stage/'proof.txt').write_text('preserve workspace contents')
        return {}
    store = WorkspaceCreationStore()
    first, _ = store.materialize(path=target, actor='alice', operation_id='owner-startup-create',
                                contents={}, initialize=initialize)
    second, _ = store.materialize(path=target, actor='alice', operation_id='owner-startup-create',
                                 contents={}, initialize=initialize)
    assert first['workspace_id'] == second['workspace_id'] and calls == ['created']
    assert (target/'proof.txt').read_text() == 'preserve workspace contents'
    assert get_workspace_store().rows([first['workspace_id']])
    failed = root/'failed-workspace'
    def fail(stage, effects):
        (stage/'partial.txt').write_text('must not publish')
        raise RuntimeError('initialization failed')
    with pytest.raises(RuntimeError,match='initialization failed'):
        store.materialize(path=failed,actor='alice',operation_id='owner-startup-fail',
                          contents={},initialize=fail)
    assert not failed.exists()
    with portal_database(schema='directory_lifecycle').read() as connection:
        rows = connection.execute("SELECT resource_id,payload,artifacts,completed FROM resource_creations WHERE actor=%s AND NOT completed", ('alice',)).fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row is not None and not row['completed']
        assert isinstance(row['payload'],dict) and isinstance(row['artifacts'],list)
    assert not get_workspace_store().rows([row['resource_id']])
