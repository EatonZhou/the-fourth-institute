"""Directory deletion commits identity changes before touching files.

:module: resident.workspace-memory
:design: decision_4aa13bc21e8e
"""
from tests.support.directory_task_support import run_directory_tasks
from pathlib import Path

import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.instance.manifest import current_instance
from management_portal.society_service.resident import workspace_domain as resident_workspace_domain
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.workspace_unregistration_test_support import workspace, call
from tests.support.resident_creation_test_support import future_creation_store, resident_domain, _new_session_payload
from tests.support.workspace_rename_test_support import workspace as resource_workspace, WID


@pytest.mark.parametrize('operation', ['identity', 'tree'])
def test_unregistration_retention_uses_the_owning_transaction(workspace, monkeypatch, operation):
    from contextlib import contextmanager
    from management_common.directory.retention import RetentionStore
    from management_common.postgres.database import PostgresDatabase
    from management_portal.resources.directory.registrations import unregister_identity, unregister_tree
    from management_portal.resources.registry_store import get_registry_store

    retention = RetentionStore()
    artifact = workspace.root / 'owned-artifact'
    artifact.mkdir()
    retention.declare(artifact, category='object_data', owner_id=WID)
    original_read = PostgresDatabase.read

    @contextmanager
    def no_additional_retention_connection(database):
        assert database.schema != retention.database.schema, 'retention borrowed another connection inside deletion'
        with original_read(database) as connection:
            yield connection

    with monkeypatch.context() as patch:
        patch.setattr(PostgresDatabase, 'read', no_additional_retention_connection)
        with pytest.raises(RuntimeError, match='rollback fixture'):
            with workspace.store.database.transaction() as connection:
                if operation == 'identity':
                    unregister_identity(WID, connection=connection, actor='sample_admin')
                else:
                    unregister_tree(workspace_ids=[WID], connection=connection, actor='sample_admin')
                assert connection.execute(f'SELECT count(*) FROM {retention.table} WHERE owner_id=%s', (WID,)).fetchone()[0] == 0
                assert connection.execute(f'SELECT count(*) FROM {retention.queue.rows} WHERE owner_id=%s', (WID,)).fetchone()[0] >= 1
                raise RuntimeError('rollback fixture')
    with retention.database.read() as connection:
        assert connection.execute(f'SELECT count(*) FROM {retention.table} WHERE owner_id=%s', (WID,)).fetchone()[0] == 1
    assert not retention.queue.status(owner_id=WID)
    assert WID in workspace.store.rows([WID])
    assert artifact.is_dir()


def test_first_retention_use_initializes_in_the_enlisted_schema(workspace, monkeypatch):
    from management_common.directory.retention import RetentionStore
    from management_common.postgres.database import PostgresDatabase

    retention = RetentionStore()
    artifact = workspace.root / 'retained'
    artifact.mkdir()
    retention.declare(artifact, category='object_data', owner_id=WID)

    def no_borrow(*args, **kwargs):
        pytest.fail('enlisted retention opened another connection or attempted installation')

    with pytest.raises(RuntimeError, match='rollback fixture'):
        with workspace.store.database.transaction() as connection:
            assert connection.execute('SELECT current_schema()').fetchone()[0] != retention.database.schema
            with monkeypatch.context() as patch:
                patch.setattr(PostgresDatabase, '_connection', no_borrow)
                patch.setattr(PostgresDatabase, 'install_schema', no_borrow)
                assert RetentionStore().release_owner(WID, connection=connection) == 1
            assert connection.execute(f'SELECT count(*) FROM {retention.table} WHERE owner_id=%s', (WID,)).fetchone()[0] == 0
            assert connection.execute(f'SELECT count(*) FROM {retention.queue.rows} WHERE owner_id=%s', (WID,)).fetchone()[0] == 1
            raise RuntimeError('rollback fixture')

    with retention.database.read() as connection:
        assert connection.execute(f'SELECT count(*) FROM {retention.table} WHERE owner_id=%s', (WID,)).fetchone()[0] == 1
    assert not retention.queue.status(owner_id=WID)
    assert artifact.is_dir()


def test_nested_unregistration_returns_workspace_and_enlists_permissions(workspace, monkeypatch):
    from management_portal.resources.directory.registrations import unregister_tree
    from management_portal import permission_system
    calls = []
    monkeypatch.setattr(permission_system, 'unregister_resources',
                        lambda ids, *, connection=None: calls.append((list(ids), connection)))
    with workspace.store.database.transaction() as connection:
        result = unregister_tree(workspace_ids=[WID], connection=connection, actor='sample_admin')
        assert WID in result['resource_ids']
        assert ([WID], connection) in calls


def apply_workspace_cleanup(workspace_id):
    from management_common.state import deletions
    from management_common.tasks.schema import task_table
    from management_portal.society_service.resident.workspace_storage import cleanup_deleted_workspace_bindings

    with get_lineage_data_store().database.read() as conn:
        cause = deletions.get(conn, 'workspace', workspace_id)['cause']
        job, = conn.execute(f'SELECT payload FROM {task_table()} WHERE task_id=%s AND kind=ANY(%s)',
                            (cause, deletions.cleanup_kinds())).fetchall()
        payload = job['payload']
        assert payload['routes']['SocietyService:workspace'] == 'SocietyService'
        objects = [obj for obj in payload['objects'] if obj['kind'] == 'workspace']
        assert workspace_id in {obj['resource_id'] for obj in objects}
    cleanup_deleted_workspace_bindings(objects, cause)


def test_unregister_bound_workspace_commits_without_waiting_for_users(
    future_creation_store, workspace,
):
    resident = resident_domain.register_resident(_new_session_payload('Directory reader'), 'sample_admin')
    resident_workspace_domain.add_resident_reference_workspace(
        resident['resident_id'], str(workspace.root), 'sample_admin', workspace_id=WID,
    )
    result = call(workspace).raise_for_error()
    assert result['deletion']['resource_id'] == WID and result['deletion']['deleted_at']
    assert workspace.store.rows([WID]) == {}
    apply_workspace_cleanup(WID)
    with get_lineage_data_store().database.read() as connection:
        assert not connection.execute(
            'SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s', (WID,),
        ).fetchall()
    from management_portal.hatg.catalog import instruction_catalog
    description = instruction_catalog()['UnregisterResource'].description
    assert '没有存活 Resident' not in description
    assert '嵌套登记和绑定' in description


@pytest.mark.parametrize('internal', [True, False])
def test_registered_ownership_decides_cleanup_regardless_of_area(workspace, internal):
    root = (current_instance().area('projects') if internal else workspace.root) / 'directory'
    root.mkdir(parents=True)
    (root / 'data').write_text('object data')
    wid = 'workspace_aaaaaaaaaaaa'
    workspace.store.ensure(wid, str(root))
    result = call(workspace, wid).raise_for_error()
    assert result['deletion']['resource_id'] == wid and result['deletion']['deleted_at']
    assert root.exists()
    assert workspace.store.rows([wid]) == {}
    cleanup = get_directory_cleanup_store()
    jobs = cleanup.status(owner_id=wid)
    assert jobs
    run_directory_tasks(cleanup)
    assert not root.exists()
    from management_portal.hatg.catalog import instruction_catalog
    description = instruction_catalog()['UnregisterResource'].description
    assert '资源归属' in description
    assert '实例区域内目录一并删除' not in description
    # The registration instruction must disclose the cleanup observed above;
    # users must not be promised retention by the entry that accepts their tree.
    registration = instruction_catalog()['RegisterWorkspace'].description
    assert '只删登记' not in registration
    assert '归属' in registration and '清理' in registration and '文件' in registration
    from management_portal.web.localization import catalog as translations
    translated = translations()[registration]['en']
    assert translated != registration
    assert 'cleans up' in translated and 'owned' in translated and 'nested' in translated
    assert 'preserves the directory' not in translated


def test_outer_directory_removes_nested_registrations_and_preserves_siblings(workspace):
    parent_id, child_id = 'workspace_aaaaaaaaaaaa', 'workspace_bbbbbbbbbbbb'
    parent = workspace.root / 'outer'
    child = parent / 'inner'
    child.mkdir(parents=True)
    sibling = workspace.root / 'unregistered-sibling'
    sibling.write_text('keep outside owned root')
    workspace.store.ensure(parent_id, str(parent))
    workspace.store.ensure(child_id, str(child))
    call(workspace, parent_id).raise_for_error()
    assert not workspace.store.rows([parent_id, child_id])
    run_directory_tasks(get_directory_cleanup_store())
    assert not parent.exists()
    assert sibling.read_text() == 'keep outside owned root'


def test_cleanup_failure_does_not_restore_registration(workspace, monkeypatch):
    from management_common.directory import cleanup_store as directory_cleanup_store
    def busy(_path):
        raise PermissionError('file is occupied')
    monkeypatch.setattr(directory_cleanup_store, 'remove_path', busy)
    call(workspace).raise_for_error()
    outcome, = run_directory_tasks(get_directory_cleanup_store())
    assert outcome['status'] == 'retry'
    assert workspace.store.rows([WID]) == {}
    assert workspace.root.exists()


def test_nested_registry_is_unregistered_in_same_transaction(workspace):
    from management_portal.resources.registry_store import get_registry_store
    registry = get_registry_store()
    repo_id, article_id = 'repo_111111111111', 'article_222222222222'
    with registry.writer('repo', 'article') as writer:
        writer.put('repo', repo_id, {'id': repo_id, 'checkouts': [{'path': str(workspace.root / 'repo')} ]})
        writer.put('article', article_id, {'id': article_id, 'roots': [{'path': str(workspace.root / 'article')} ]})
    call(workspace).raise_for_error()
    assert registry.get('repo', repo_id) is None
    assert registry.get('article', article_id) is None


def test_deleted_owned_workspace_does_not_destroy_resident_reads_or_revive_on_save(
    future_creation_store, workspace,
):
    from management_portal.society_service.resident.catalog import get_catalog
    resident = resident_domain.register_resident(_new_session_payload('Owner'), 'sample_admin')
    wid = resident['owned_workspace_id']
    call(workspace, wid).raise_for_error()
    current = get_catalog().get(resident['resident_id'])
    assert current['owned_workspace'] == {'workspace_id': wid, 'path': ''}
    assert current['default_cwd'] == ''
    get_lineage_data_store().put_resident_record(resident['resident_id'], current)
    assert not workspace.store.rows([wid])
    assert not get_catalog().get(resident['resident_id']).get('deleted_at')


def test_workspace_identity_deletion_enlists_binding_cleanup_and_projection(future_creation_store, workspace, monkeypatch):
    from management_portal.resources.workspace.store import now
    resident = resident_domain.register_resident(_new_session_payload('Nested binding'), 'sample_admin')
    resident_workspace_domain.add_resident_reference_workspace(
        resident['resident_id'], str(workspace.root), 'sample_admin', workspace_id=WID,
    )
    store = get_lineage_data_store()
    with store.database.transaction() as connection:
        get_directory_cleanup_store().lock(connection)
        workspace.store.mark_deleted(WID, deleted_at=now(), deleted_by='sample_admin', connection=connection)
        assert connection.execute('SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s', (WID,)).fetchone()
    from management_portal.society_service.resident.lifecycle import ResidentLifecycleOperations
    enqueue = ResidentLifecycleOperations.enqueue_cleanup

    def fail_after_enqueue(self, rid, steps, *, connection):
        enqueue(self, rid, steps, connection=connection)
        raise RuntimeError("interrupted after projection admission")

    with monkeypatch.context() as patch:
        patch.setattr(ResidentLifecycleOperations, "enqueue_cleanup", fail_after_enqueue)
        with pytest.raises(RuntimeError, match="after projection admission"):
            apply_workspace_cleanup(WID)
    with store.database.read() as connection:
        assert connection.execute("SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s", (WID,)).fetchone()
    apply_workspace_cleanup(WID)
    from management_common.tasks.schema import task_table
    with store.database.read() as connection:
        assert not connection.execute('SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s', (WID,)).fetchall()
        job, = connection.execute(f"SELECT progress FROM {task_table()} WHERE kind=%s AND subject=%s "
                                  "AND state NOT IN ('succeeded','cancelled')",
                                  ('society.workspace_document', resident['resident_id'])).fetchall()
        assert {'kind': 'workspace_document', 'resident_id': resident['resident_id']} in job['progress']['steps']


def test_resource_outer_directory_uses_the_same_workspace_cascade(future_creation_store, workspace):
    from management_portal.resources.directory.registrations import register_owned, unregister_owned
    outer, wid = workspace.root / 'outer', 'workspace_aaaaaaaaaaaa'
    nested = outer / 'nested'
    nested.mkdir(parents=True)
    workspace.store.ensure(wid, str(nested))
    resident = resident_domain.register_resident(_new_session_payload('Resource reader'), 'sample_admin')
    resident_workspace_domain.add_resident_reference_workspace(
        resident['resident_id'], str(nested), 'sample_admin', workspace_id=wid,
    )
    register_owned('knowledge', 'experiment_111111111111', [outer])
    unregister_owned('knowledge', 'experiment_111111111111', actor='sample_admin')
    assert not workspace.store.rows([wid])
    apply_workspace_cleanup(wid)
    with get_lineage_data_store().database.read() as connection:
        bindings = connection.execute('SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s', (wid,)).fetchall()
        assert not bindings
    run_directory_tasks(get_directory_cleanup_store())
    assert not outer.exists()
