"""A deleted Project name is reusable for a new instance (Project Design).

:module: workflow.project

:feature: workbench
"""
from __future__ import annotations
from tests.support.directory_task_support import run_directory_tasks

import json
import pytest

from tests.support.directory_fixture_support import install_directory_owners


def test_project_name_can_be_recreated_after_directory_cleanup(tmp_path, monkeypatch):
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.features import registry as portal_features; from management_portal.resources import project_registry
    from management_portal.resources.directory.registrations import is_deleted
    from management_portal.resources.providers import project
    from management_portal.society_service import project_domain
    from tests.support.registry_support import write_projects

    install_directory_owners()
    projects_root = tmp_path / "Projects"
    monkeypatch.setattr(project, "PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(project_domain, "PROJECTS_ROOT", projects_root)
    # This empty Project has no application-owned workbenches or Lineages.
    contributions = portal_features.contributions
    monkeypatch.setattr(portal_features, "contributions",
                        lambda hook: [] if hook.startswith('project.') else contributions(hook))
    write_projects({"projects": [], "status_vocab": ["active"]})
    payload = {"id": "SameName", "project_type": "company"}
    first = project.create_project(payload, actor="alice", operation_id="first-instance")
    assert first["resource_id"] == "SameName"
    assert (projects_root / "SameName" / "summary.md").is_file()
    project.save_project_summary("SameName", "# Old instance private summary\n")

    deleted = project_domain.delete_project("SameName", "alice")
    queue = get_directory_cleanup_store()
    run_directory_tasks(queue)
    from management_portal.resources import project_deletion_effects
    from management_portal.workbench.resource_lifecycle import finish_resource_releases
    from tests.support.project_deletion_test_support import finish_project_cleanup
    finish_project_cleanup('SameName', monkeypatch)
    completion = project_deletion_effects.status_for_actor('SameName', 'alice')['effects']
    assert completion['status'] == 'complete', completion
    assert finish_resource_releases(['SameName']) == []
    rows = queue.status(owner_id="SameName")
    assert rows and all(row["status"] == "completed" for row in rows)
    assert project_registry.load()["projects"] == []
    assert not (projects_root / "SameName").exists()
    print(json.dumps({"deleted_project": deleted["project_id"],
                      "cleanup_statuses": [row["status"] for row in rows],
                      "directory_exists": (projects_root / "SameName").exists(),
                      "identity_tombstone": is_deleted("SameName")}))

    second = project.create_project(payload, actor="alice", operation_id="second-instance")
    assert second["resource_id"] == "SameName"
    assert (projects_root / "SameName" / "summary.md").is_file()
    assert "Old instance private summary" not in project.project_summary("SameName")["text"]
    assert project.project_summary("SameName")["text"].startswith("# SameName\n")
    with pytest.raises(ValueError, match='retired instance'):
        project.create_project(payload, actor='alice', operation_id='first-instance')
    from management_portal.resources.registry_store import get_registry_store
    registry = get_registry_store()
    with registry.database.readonly_snapshot() as conn:
        from management_common.tasks.schema import task_table
        job = conn.execute(f"SELECT task_id, result_ref FROM {task_table()} WHERE kind='resource-creation' AND subject='SameName' AND state='succeeded' AND result_ref->>'retired'='true'").fetchone()
        archive = job['result_ref']['creation']
        assert job['task_id'] == archive['operation_id'] and archive['resource_id'] == 'SameName'
        assert conn.execute("SELECT to_regclass('registry_documents')").fetchone()[0] is None
    # A second deletion must enqueue a fresh physical operation for this name.
    project_domain.delete_project('SameName', 'alice')
    run_directory_tasks(queue)
    assert not (projects_root / 'SameName').exists()
    finish_project_cleanup('SameName', monkeypatch)
    assert project_deletion_effects.status_for_actor('SameName', 'alice')['effects']['status'] == 'complete'
    assert finish_resource_releases(['SameName']) == []
    project.create_project(payload, actor='bob', operation_id='third-instance')
    assert project_registry.project('SameName')['created_by'] == 'bob'


@pytest.fixture
def project_cycle(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.features import registry as portal_features; from management_portal.resources import project_registry
    from management_portal.resources import project_deletion_effects as effects
    from management_portal.resources.providers import project
    from management_portal.society_service import project_domain
    from management_portal.workbench.resource_lifecycle import finish_resource_releases
    from tests.support.registry_support import write_projects

    install_directory_owners()
    root = tmp_path / 'Projects'
    monkeypatch.setattr(project, 'PROJECTS_ROOT', root)
    monkeypatch.setattr(project_domain, 'PROJECTS_ROOT', root)
    contributions = portal_features.contributions
    monkeypatch.setattr(portal_features, 'contributions',
                        lambda hook: [] if hook.startswith('project.') else contributions(hook))
    write_projects({'projects': [], 'status_vocab': ['active']})
    payload = {'id': 'SameName', 'project_type': 'company'}
    def create(operation='first', actor='alice'):
        return project.create_project(payload, actor=actor, operation_id=operation)
    from tests.support.project_deletion_test_support import finish_project_cleanup

    def finish_effects():
        finish_project_cleanup('SameName', monkeypatch)
        assert effects.status_for_actor('SameName', 'alice')['effects']['status'] == 'complete'

    def finish(*, omit=None):
        if omit != 'directory':
            run_directory_tasks(get_directory_cleanup_store())
        if omit != 'effects':
            finish_effects()
        if omit != 'projection':
            assert finish_resource_releases(['SameName']) == []
    return SimpleNamespace(create=create, delete=lambda: project_domain.delete_project('SameName', 'alice'),
                           finish=finish, finish_effects=finish_effects, root=root/'SameName', registry=project_registry, effects=effects)


def normalized_archive(saved):
    from copy import deepcopy
    from datetime import datetime
    result = deepcopy(saved)
    result['created_at'] = datetime.fromisoformat(result['created_at'])
    for artifact in result['artifacts']:
        if 'writer' in artifact:
            writer = artifact['writer']
            writer['token'] = writer.pop('generation')
    return result


def assert_retired_journal(original):
    from management_portal.resources.creation import get_resource_creation

    with pytest.raises(KeyError):
        get_resource_creation(original['resource_id'])
    assert_archived_creation(original)


def assert_archived_creation(original):
    from management_common.tasks import store

    with store.database().read() as connection:
        job = store.read_task(connection, 'resource-creation', original['operation_id'])
    assert (job['actor'], job['subject'], job['state']) == (original['actor'], original['resource_id'], 'succeeded')
    assert job['result_ref']['retired'] and job['result_ref']['deletion_cause']
    saved = job['result_ref']['creation']
    assert normalized_archive(saved) == original


@pytest.mark.parametrize('pending', ['directory', 'effects', 'projection'])
def test_recreation_waits_for_all_old_deletion_owners(project_cycle, pending):
    from datetime import datetime
    from management_portal.resources.directory.registrations import is_deleted
    from management_portal.resources.creation import get_resource_creation
    from management_portal.resources.registry_store import get_registry_store
    c = project_cycle
    c.create()
    original = get_resource_creation('SameName')
    c.delete()
    c.finish(omit=pending)
    expected = (ValueError, 'Previous deletion cleanup has not completed') if pending == 'effects' else (RuntimeError, 'pending')
    with pytest.raises(expected[0], match=expected[1]):
        c.create('replacement', 'bob')
    assert is_deleted('SameName')
    if pending == 'effects':
        assert get_resource_creation('SameName') == original
    else:
        assert_retired_journal(original)
    assert c.registry.project('SameName') is None
    c.finish()
    c.create('replacement', 'bob')
    assert not is_deleted('SameName')
    from management_common.tasks.store import read_task
    with get_registry_store().database.readonly_snapshot() as conn:
        history = read_task(conn, 'resource-creation', original['operation_id'])
    assert history['result_ref']['retired'] and history['actor'] == original['actor']
    archived = history['result_ref']['creation']
    assert normalized_archive(archived) == original


def test_recreated_project_gets_new_creator_permissions_and_registration_retry(project_cycle, monkeypatch):
    from tests.support.permission_test_support import enable
    from management_portal.permission_system import par
    from management_portal.resources.registry_store import get_registry_store
    c = project_cycle
    permissions = enable(monkeypatch)
    permissions.users('alice', 'bob', category='intern')
    c.create()
    assert permissions.holds('alice', '@full', 'SameName')
    receipt = c.delete()
    from management_common.state import deletions
    from management_common.tasks.store import read_task
    with get_registry_store().database.readonly_snapshot() as conn:
        cause = deletions.get(conn, 'project', 'SameName')['cause']
    c.finish()
    def refused(*args, **kwargs):
        raise RuntimeError('placement rejected')
    with monkeypatch.context() as patch:
        patch.setattr(par.PARPermissions, 'register_project_permissions', refused)
        with pytest.raises(RuntimeError, match='placement rejected'):
            c.create('replacement', 'bob')
    assert c.registry.project('SameName') is None
    assert not permissions.holds('bob', '@full', 'SameName')
    c.create('replacement', 'bob')
    assert permissions.holds('bob', '@full', 'SameName')
    assert not permissions.holds('alice', '@full', 'SameName')
    assert c.registry.project('SameName')['created_by'] == 'bob'
    with pytest.raises(KeyError):
        c.effects.status_for_actor('SameName', 'alice')
    for _ in range(2):
        with pytest.raises(ValueError, match='another generation or actor'):
            c.effects.resume_deletion('SameName', deleted_by='alice', deleted_at=receipt['deleted_at'],
                                      deletion_id=receipt['deletion_id'])
    assert permissions.holds('bob', '@full', 'SameName')
    with get_registry_store().database.readonly_snapshot() as conn:
        history = read_task(conn, deletions.cleanup_kind('SocietyService'), cause)
    assert history['state'] == 'succeeded' and history['payload']['project']['deleted_by'] == 'alice'


@pytest.mark.parametrize('replacement', ['directory', 'symlink'])
def test_reuse_never_adopts_a_foreign_path_and_rolls_back_archival(project_cycle, tmp_path, replacement):
    from management_portal.resources.creation import get_resource_creation
    from management_portal.resources.directory.registrations import is_deleted
    from management_portal.resources.registry_store import get_registry_store
    c = project_cycle
    c.create()
    original = get_resource_creation('SameName')
    c.delete()
    c.finish()
    if replacement == 'directory':
        c.root.mkdir()
        (c.root/'foreign').write_text('keep')
    else:
        destination = tmp_path/'foreign'
        destination.mkdir()
        (destination/'foreign').write_text('keep')
        c.root.symlink_to(destination, target_is_directory=True)
    with pytest.raises((FileExistsError, PermissionError)):
        c.create('replacement')
    assert (c.root/'foreign').read_text() == 'keep'
    assert is_deleted('SameName')
    assert_retired_journal(original)


def test_normal_creation_cannot_reuse_project_deletion_record(project_cycle):
    from management_portal.resources.creation import Creation
    c = project_cycle
    c.create()
    c.delete()
    c.finish()
    with pytest.raises(KeyError):
        with Creation('SameName', actor='alice', payload={}, operation_id='generic').prepare([(c.root, 'directory')]):
            pytest.fail('generic Creation must not revive deleted identities')


def test_old_scope_cannot_claim_replacement_and_provenance_survives(project_cycle):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    c = project_cycle
    store = LifecycleStore()
    old = store.open('old', actor='alice', run_id='old', case_id='case')
    new = store.open('new', actor='bob', run_id='new', case_id='case')
    with lifecycle_scope(old, actor='alice'):
        c.create()
        from management_portal.resources.creation import get_resource_creation
        original = get_resource_creation('SameName')
        assert original['scope_id'] == old
    c.delete()
    c.finish()
    with lifecycle_scope(new, actor='bob'), pytest.raises(ValueError, match='allocation scope is still open'):
        c.create('replacement', 'bob')
    store.seal(old)
    store.released(old, 'SameName')
    store.complete(old)
    with lifecycle_scope(new, actor='bob'):
        c.create('replacement', 'bob')
    assert_archived_creation(original)
    assert get_resource_creation('SameName')['scope_id'] == new
    assert not store.owns(old, 'SameName')
    assert store.owns(new, 'SameName')
    assert store.pending(old) == []
    assert store.pending(new) == ['SameName']
    store.released(old, 'SameName')
    assert store.pending(new) == ['SameName']


def test_same_open_scope_keeps_ownership_of_recreated_project(project_cycle):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    c = project_cycle
    store = LifecycleStore()
    scope = store.open('same', actor='alice', run_id='same', case_id='case')
    with lifecycle_scope(scope, actor='alice'):
        c.create()
        c.delete()
        c.finish()
        with pytest.raises(ValueError, match='allocation scope is still open'):
            c.create('replacement')
    assert store.pending(scope) == ['SameName']
    assert c.registry.project('SameName') is None
    store.seal(scope)
    store.released(scope, 'SameName')
    store.complete(scope)
    successor = store.open('successor', actor='alice', run_id='next', case_id='case')
    with lifecycle_scope(successor, actor='alice'):
        c.create('replacement')
    assert store.pending(scope) == [] and store.pending(successor) == ['SameName']


def test_running_old_effects_finish_before_new_creation(project_cycle, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from contextlib import contextmanager
    from contextvars import copy_context
    from threading import Event, get_ident
    from management_common.state import cleanup_rpc
    from management_portal.resources import project_deletion_plan

    c = project_cycle

    def exercise(confirmed, patch):
        c.create(f'original-{confirmed}')
        c.delete()
        c.finish(omit='effects')
        entered, release, creating = Event(), Event(), Event()
        can_acknowledge = Event()
        permissions = project_deletion_plan._permissions
        exclusive = c.effects.exclusive
        run_cleanup = cleanup_rpc.run_cleanup

        def delayed(entry):
            entered.set()
            assert release.wait(15)
            return permissions(entry)

        def cleanup(cause, payload):
            run_cleanup(cause, payload)
            assert can_acknowledge.wait(15)

        def create():
            creator = get_ident()

            @contextmanager
            def ordered_lock(project_id):
                if get_ident() != creator:
                    with exclusive(project_id):
                        yield
                    return
                creating.set()
                with exclusive(project_id):
                    assert release.is_set()
                    if confirmed:
                        # Schedule this caller after Society commits its cleanup receipt.
                        effects.result(timeout=15)
                    yield

            patch.setattr(c.effects, 'exclusive', ordered_lock)
            return c.create(f'replacement-{confirmed}', 'bob')

        patch.setattr(project_deletion_plan, '_permissions', delayed)
        patch.setattr(cleanup_rpc, 'run_cleanup', cleanup)
        with ThreadPoolExecutor(2) as pool:
            effects = pool.submit(copy_context().run, c.finish_effects)
            assert entered.wait(15)
            creation = pool.submit(copy_context().run, create)
            try:
                assert creating.wait(15)
                with pytest.raises(TimeoutError):
                    creation.result(timeout=0.1)
                release.set()
                if confirmed:
                    can_acknowledge.set()
                    assert creation.result(timeout=15)['resource_id'] == 'SameName'
                    assert c.registry.project('SameName')['created_by'] == 'bob'
                else:
                    with pytest.raises(ValueError, match='Previous deletion cleanup has not completed'):
                        creation.result(timeout=15)
                    assert c.registry.project('SameName') is None
            finally:
                release.set()
                can_acknowledge.set()
            effects.result(timeout=15)

    for confirmed in (False, True):
        with monkeypatch.context() as patch:
            exercise(confirmed, patch)


def test_legacy_project_without_creation_journal_can_be_recreated(project_cycle):
    from management_common.portal.database import portal_database
    from management_portal.resources.creation import get_resource_creation
    c = project_cycle
    c.create()
    # Historical Project registrations predate the durable creation journal.
    with portal_database(schema='directory_lifecycle').transaction() as connection:
        connection.execute('DELETE FROM resource_creations WHERE resource_id=%s', ('SameName',))
    c.delete()
    c.finish()
    c.create('replacement', 'bob')
    assert get_resource_creation('SameName')['actor'] == 'bob'
