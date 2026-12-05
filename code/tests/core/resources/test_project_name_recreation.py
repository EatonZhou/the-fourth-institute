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
    completion = project_deletion_effects.run('SameName')['effects']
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
        row = conn.execute("SELECT document_id, revision, document_json FROM retired_creation_records").fetchone()
        assert row['document_id'] == row['document_json']['operation_id']
        assert row['document_json']['resource_id'] == 'SameName'
        assert row['revision'] == registry.revision('retired_resource_creations')
        assert not conn.execute("SELECT 1 FROM registry_documents WHERE collection='retired_resource_creations'").fetchone()
    # A second deletion must enqueue a fresh physical operation for this name.
    project_domain.delete_project('SameName', 'alice')
    run_directory_tasks(queue)
    assert not (projects_root / 'SameName').exists()
    assert project_deletion_effects.run('SameName')['effects']['status'] == 'complete'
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
    from management_common.state import cleanup_rpc, deletions
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources import isa as resource_isa
    from management_portal.hatg import kernel

    from management_portal.society_service import isa as society_isa
    from management_portal.web.web_isa import build_kernel as build_web_kernel
    from tests.support.runtime_configuration_support import configure_service_mode
    configure_service_mode("web", "local")
    for build in (resource_isa.build_kernel, society_isa.build_kernel, build_web_kernel):
        local = build()
        local.store.install()
        monkeypatch.setitem(kernel._KERNELS, local.owner, local)

    def local_exchange(service, addresses, method, params, *, actor, **kwargs):
        assert method == cleanup_rpc.METHOD
        target = next(name for name, short in deletions.SERVICES.items() if short == service)
        return cleanup_rpc.receive(target, actor, **params)
    monkeypatch.setattr(cleanup_rpc, 'exchange', local_exchange)

    def finish_effects():
        with tasks.database().transaction() as conn:
            record = deletions.get(conn, 'project', 'SameName')
            kind, cause = 'deletion-cleanup.society', record['cause']
            if tasks.read_task(conn, kind, cause)['state'] == 'succeeded':
                return
            attempt = tasks.claim_one(conn, 'project-fixture', kind, cause,
                                      owner_service='SocietyService', lease_seconds=60)
        assert attempt is not None
        with attempt_scope(attempt):
            deletions.run_cleanup(cause, attempt['payload'])
        with tasks.database().transaction() as conn:
            assert tasks.finish(conn, attempt)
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


def assert_retired_journal(original):
    from datetime import datetime
    from management_common.tasks import store
    from management_portal.resources.creation import get_resource_creation

    with pytest.raises(KeyError):
        get_resource_creation(original['resource_id'])
    with store.database().read() as connection:
        job = store.read_task(connection, 'resource-creation', original['operation_id'])
    assert (job['actor'], job['subject'], job['state']) == (original['actor'], original['resource_id'], 'succeeded')
    assert job['result_ref']['retired'] and job['result_ref']['deletion_cause']
    saved = job['result_ref']['creation']
    assert {**saved, 'created_at': datetime.fromisoformat(saved['created_at'])} == original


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
    assert {**archived, 'created_at': datetime.fromisoformat(archived['created_at'])} == original


def test_recreated_project_gets_new_creator_permissions_and_registration_retry(project_cycle, monkeypatch):
    from tests.support.permission_test_support import enable
    from management_portal.permission_system import par
    from management_portal.resources.registry_store import get_registry_store
    c = project_cycle
    permissions = enable(monkeypatch)
    permissions.users('alice', 'bob', category='intern')
    c.create()
    assert permissions.holds('alice', '@admin', 'SameName')
    c.delete()
    c.finish()
    def refused(*args, **kwargs):
        raise RuntimeError('placement rejected')
    with monkeypatch.context() as patch:
        patch.setattr(par.PARPermissions, 'sync_resource', refused)
        with pytest.raises(RuntimeError, match='placement rejected'):
            c.create('replacement', 'bob')
    assert c.registry.project('SameName') is None
    assert not permissions.holds('bob', '@admin', 'SameName')
    c.create('replacement', 'bob')
    assert permissions.holds('bob', '@admin', 'SameName')
    assert not permissions.holds('alice', '@admin', 'SameName')
    assert c.registry.project('SameName')['created_by'] == 'bob'
    with pytest.raises(KeyError):
        c.effects.status_for_actor('SameName', 'alice')
    for _ in range(2):
        c.effects.run('SameName')
    assert permissions.holds('bob', '@admin', 'SameName')
    history = get_registry_store().documents('project_instance_history')
    assert len(history) == 1 and next(iter(history.values()))['deleted_by'] == 'alice'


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
    c.delete()
    c.finish()
    with lifecycle_scope(new, actor='bob'), pytest.raises(RuntimeError, match='lifecycle cleanup'):
        c.create('replacement', 'bob')
    store.seal(old)
    store.released(old, 'SameName')
    store.complete(old)
    with lifecycle_scope(new, actor='bob'):
        c.create('replacement', 'bob')
    assert store.owns(old, 'SameName')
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
        c.create('replacement')
    assert store.pending(scope) == ['SameName']


def test_running_old_effects_finish_before_new_creation(project_cycle, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from contextvars import copy_context
    c = project_cycle
    c.create()
    c.delete()
    c.finish(omit='effects')
    entered, release, creating = Event(), Event(), Event()
    original = c.effects._permissions
    def delayed(entry):
        entered.set()
        assert release.wait(5)
        return original(entry)
    monkeypatch.setattr(c.effects, '_permissions', delayed)
    def create():
        creating.set()
        return c.create('replacement', 'bob')
    with ThreadPoolExecutor(2) as pool:
        effects = pool.submit(copy_context().run, c.finish_effects)
        if not entered.wait(5):
            effects.result(timeout=5)
            pytest.fail("Deletion finished without running the permissions effect")
        creation = pool.submit(copy_context().run, create)
        try:
            assert creating.wait(5)
            with pytest.raises(TimeoutError):
                creation.result(timeout=0.1)
        finally:
            release.set()
        effects.result(timeout=5)
        assert creation.result(timeout=5)['resource_id'] == 'SameName'
    assert c.registry.project('SameName')['created_by'] == 'bob'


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
