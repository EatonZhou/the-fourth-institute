"""Object deletion owns its directory cleanup in the identity transaction.

:module: resident.workspace-memory
:design: decision_4aa13bc21e8e
"""
from tests.support.directory_task_support import run_directory_tasks
import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.instance.manifest import current_instance
from management_portal.society_service.resident.workspace_deletion import delete_workspaces, remove_deleted_folder
from tests.support.workspace_unregistration_test_support import workspace
from tests.support.workspace_rename_test_support import workspace as resource_workspace
from tests.support.resident_creation_test_support import future_creation_store, resident_domain, _new_session_payload


def test_invalid_outer_root_does_not_unregister_descendants(workspace):
    root = current_instance().area('projects')
    child = root / 'registered-child'
    child.mkdir(parents=True)
    wid = 'workspace_998877665544'
    workspace.store.ensure(wid, str(child))
    from management_portal.society_service.state_store import get_lineage_data_store
    with pytest.raises(ValueError, match='root|ancestor'):
        get_lineage_data_store().database.write(lambda c: delete_workspaces(
            c, paths=[root], deleted_at='2026-11-02T00:00:00Z', deleted_by='sample_admin',
        ))
    assert workspace.store.rows([wid])


def test_folder_cleanup_requires_owner_transaction(workspace):
    with pytest.raises(TypeError):
        remove_deleted_folder(workspace.root)


def test_folder_cleanup_and_nested_registration_rollback_together(workspace):
    from management_portal.society_service.state_store import get_lineage_data_store
    wid = 'workspace_998877665544'
    child = workspace.root / 'child'
    child.mkdir()
    workspace.store.ensure(wid, str(child))
    with pytest.raises(RuntimeError, match='abort owner'):
        with get_lineage_data_store().database.transaction() as connection:
            remove_deleted_folder(workspace.root, connection=connection,
                                  owner_id='resident_112233445566', actor='sample_admin')
            assert not workspace.store.rows([wid], connection=connection)
            raise RuntimeError('abort owner')
    assert workspace.store.rows([wid])
    assert not get_directory_cleanup_store().status(owner_id='resident_112233445566')


def test_owner_tree_deletes_bound_workspaces_without_stopping_reader(future_creation_store):
    from pathlib import Path
    from management_portal.society_service.resident import workspace_domain as resident_workspace_domain, catalog as resident_catalog; from management_portal.society_service.lineage import lifecycle as lineage_lifecycle
    from management_portal.resources.workspace.store import get_workspace_store
    owner = resident_domain.register_resident(_new_session_payload('Owner'), 'sample_admin')
    reader = resident_domain.register_resident(_new_session_payload('Reader'), 'sample_admin')
    path = Path(owner['owned_workspace']['path'])
    (path / 'keep-until-cleanup').write_text('data')
    resident_workspace_domain.add_resident_reference_workspace(reader['resident_id'], str(path), 'sample_admin',
                                                               workspace_id=owner['owned_workspace_id'])
    lineage_lifecycle.delete_lineage(owner['lineage_id'], 'sample_admin')
    from management_portal.resources.directory.registrations import is_deleted
    assert all(is_deleted(identity) for identity in (
        owner['resident_id'], owner['lineage_id'], owner['owned_workspace_id']))
    assert path.exists()
    assert not get_workspace_store().rows([owner['owned_workspace_id']])
    current_reader = resident_catalog.get_catalog().get(reader['resident_id'])
    assert current_reader['intake_open'] is True
    assert owner['owned_workspace_id'] not in {b['workspace_id'] for b in current_reader['workspace_bindings']}
    run_directory_tasks(get_directory_cleanup_store())
    assert not path.exists()


def test_external_workspace_follows_its_owner(future_creation_store, tmp_path):
    from management_portal.society_service.lineage import lifecycle as lineage_lifecycle
    from management_portal.resources.workspace.store import get_workspace_store
    owner = resident_domain.register_resident(_new_session_payload('Owner'), 'sample_admin')
    external = tmp_path / 'external'
    external.mkdir()
    wid = 'workspace_aabbccddeeff'
    get_workspace_store().ensure(wid, str(external), owner_id=owner['resident_id'])
    lineage_lifecycle.delete_lineage(owner['lineage_id'], 'sample_admin')
    assert not get_workspace_store().rows([wid])
    run_directory_tasks(get_directory_cleanup_store())
    assert not external.exists()


def test_nested_resource_other_checkout_expands_workspace_cascade(workspace, tmp_path):
    from management_portal.resources.registry_store import get_registry_store
    from management_portal.society_service.state_store import get_lineage_data_store
    registry = get_registry_store()
    external = tmp_path / 'other-checkout'
    child = external / 'workspace'
    child.mkdir(parents=True)
    wid = 'workspace_998877665544'
    workspace.store.ensure(wid, str(child))
    rid = 'repo_112233445566'
    with registry.writer('repo') as writer:
        writer.put('repo', rid, {'id': rid, 'checkouts': [
            {'path': str(workspace.root / 'repo'), 'owner_id': rid},
            {'path': str(external), 'owner_id': rid}]})
    get_lineage_data_store().database.write(lambda connection: remove_deleted_folder(
        workspace.root, connection=connection, owner_id='owner', actor='sample_admin'))
    assert not workspace.store.rows([wid])
    assert registry.get('repo', rid) is None


@pytest.mark.parametrize('terminal', ['cancelled', 'running'])
def test_deletion_cancels_execution_before_identity_commit(future_creation_store, monkeypatch, terminal):
    from types import SimpleNamespace
    from management_portal.society_service.lineage import lifecycle as lineage_lifecycle; from management_portal.society_service.resident import catalog as resident_catalog
    from management_portal.society_service.state_store import get_lineage_data_store
    from management_portal.society_service.domain_ports import execution_port
    owner = resident_domain.register_resident(_new_session_payload('Running'), 'sample_admin')
    rid = owner['resident_id']
    events = []
    monkeypatch.setattr(get_lineage_data_store(), 'resident_execution_record', lambda _: {
        'execution_id': 'execution-test', 'submitted_at': '2026-11-02T00:00:00Z', 'actor': 'sample_admin'})
    def cancel(execution_id, **kwargs):
        assert resident_catalog.get_catalog().get(rid)['resident_id'] == rid
        events.append('cancel')
    def wait(execution_id, **kwargs):
        assert events == ['cancel']
        events.append('wait')
        return {'status': terminal}
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(cancel=cancel, wait=wait))
    if terminal == 'running':
        with pytest.raises(RuntimeError, match='termination'):
            lineage_lifecycle.delete_lineage(owner['lineage_id'], 'sample_admin')
        assert resident_catalog.get_catalog().get(rid)['resident_id'] == rid
        assert not get_directory_cleanup_store().status(owner_id=rid)
    else:
        lineage_lifecycle.delete_lineage(owner['lineage_id'], 'sample_admin')
        assert get_directory_cleanup_store().status(owner_id=rid)
    assert events == ['cancel', 'wait']


def test_project_queue_failure_rolls_back_children_without_publishing_tombstones(future_creation_store, monkeypatch):
    from management_portal.society_service import project_domain, project_folders; from management_portal.society_service.resident import catalog as resident_catalog
    from management_portal.society_service.resident.resource_projection import ResidentResourcePublisher
    from tests.support.registry_support import write_projects
    from management_portal.hatg.contracts import InstructionError
    owner = resident_domain.register_resident(_new_session_payload('Project child'), 'sample_admin')
    project_root = project_folders.project_root_for_id('project_test')
    write_projects({'schema_version': 1, 'projects': [{
        'id': 'project_test', 'path': str(project_root),
        'directory': {'owner_id': 'project_test'}}]})
    published = []
    monkeypatch.setattr(ResidentResourcePublisher, 'confirm_tombstone', lambda self, rid: published.append(rid))
    from management_common.directory.cleanup_store import DirectoryCleanupStore
    enqueue = DirectoryCleanupStore.enqueue
    def fail_project(self, path, **kwargs):
        if kwargs['owner_id'] == 'project_test':
            raise RuntimeError('project queue unavailable')
        return enqueue(self, path, **kwargs)
    monkeypatch.setattr(DirectoryCleanupStore, 'enqueue', fail_project)
    with pytest.raises(InstructionError, match='project queue unavailable'):
        project_domain.delete_project('project_test', 'sample_admin')
    assert resident_catalog.get_catalog().get(owner['resident_id'])['resident_id'] == owner['resident_id']
    assert not get_directory_cleanup_store().status(owner_id=owner['resident_id'])
    from management_portal.resources.directory.registrations import is_deleted
    assert not any(is_deleted(identity) for identity in ('project_test', owner['resident_id'], owner['lineage_id']))
    assert published == []
