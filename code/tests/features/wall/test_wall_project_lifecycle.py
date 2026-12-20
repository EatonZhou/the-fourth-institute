"""WALL registration ownership through parent deletion and historical orphan recovery.

:module: workflow.wall
:design: decision_06defc47e960, decision_4648f7fa3295
"""
import pytest

from management_portal.features.wall import backend as wall
from management_portal.features.wall import store
from management_portal.hatg.contracts import InstructionError
from management_portal.resources import project_registry
from management_common.state import deletions
from management_common.tasks import store as task_store
from management_portal.society_service import project_domain
from tests.support.permission_test_support import Fact, permissions
from tests.support.project_deletion_test_support import _configure_project


def _register(root, parent, actor):
    root.mkdir(exist_ok=True)
    (root / "SPEC.md").write_text("# keep\n")
    return wall.register({"root": str(root), "project_id": parent}, actor)["project"]["id"]


def _audit(key):
    from management_common.state import deletions
    with store.database().read() as db:
        row = deletions.get(db, "wall", key)
    return [dict(wall_id=key, project_id=row["project_id"], actor=row["deleted_by"],
                 authority=row["cause"].split(":")[0])] if row else []


def _setup(monkeypatch, tmp_path, permissions):
    root, *_ = _configure_project(monkeypatch, tmp_path)
    with project_registry.mutate() as reg:
        reg["projects"].append({"id": "Other", "path": str(tmp_path / "Other"), "directory": {"owner_id": "Other"}})
    permissions.users("alice", "bob", category="intern")
    permissions.place(Fact("project", "Example"), Fact("project", "Other"))
    permissions.grant("alice", "Example", a="@admin")
    permissions.grant("bob", "Other", a="@admin")
    monkeypatch.setattr(wall, "WALL_LOCK_ROOT", tmp_path / "locks")
    return root


def test_parent_requires_unregister_before_deletion(monkeypatch, tmp_path, permissions):
    parent = _setup(monkeypatch, tmp_path, permissions)
    source = tmp_path / "engineering"
    key = _register(source, "Example", "alice")
    other = _register(tmp_path / "unrelated", "Other", "bob")
    with pytest.raises(ValueError, match="其他 Project"):
        wall.register({"root": str(source), "project_id": "Other"}, "bob")
    with pytest.raises(InstructionError, match=key) as err:
        project_domain.delete_project("Example", "alice")
    assert err.value.commit_state == "not_committed"
    with task_store.database().read() as connection:
        assert deletions.get(connection, "project", "Example") is None
    assert parent.is_dir() and project_registry.project("Example")
    with pytest.raises(PermissionError, match="UpdateProject"):
        wall.unregister({"project": key, "project_id": "Other"}, "bob")
    assert not _audit(key)
    assert wall.unregister({"project": key}, "alice") == {"removed": True}
    assert _audit(key) == [dict(wall_id=key, project_id="Example", actor="alice", authority="UpdateProject")]
    assert project_domain.delete_project("Example", "alice")["deleted_by"] == "alice"
    assert (source / "SPEC.md").read_text() == "# keep\n"
    assert wall.project(other, "bob")["project_id"] == "Other"


def test_orphan_cleanup_requires_exact_missing_parent_and_shared_admin(monkeypatch, tmp_path, permissions):
    _setup(monkeypatch, tmp_path, permissions)
    permissions.administrator("admin")
    source = tmp_path / "orphan"
    key = _register(source, "Example", "alice")
    other = _register(tmp_path / "unrelated", "Other", "bob")
    request = {"project": key, "orphaned_project_id": "Example"}
    with pytest.raises(ValueError, match="仍存在"):
        wall.unregister(request, "admin")
    with project_registry.mutate() as reg:
        reg["projects"] = [p for p in reg["projects"] if p["id"] != "Example"]
    # A successor must not gain authority over this engineering root by name reuse.
    from management_portal.resources import project_rename
    from management_portal.resources.providers import project as provider
    monkeypatch.setattr(provider, "PROJECTS_ROOT", tmp_path / "new-projects")
    with pytest.raises(ValueError, match=key):
        provider.create_project({"id": "Example"}, actor="bob", operation_id="successor")
    with pytest.raises(ValueError, match=key):
        project_rename.plan("Other", "Example")
    assert project_registry.project("Example") is None
    with pytest.raises(PermissionError):
        wall.unregister(request, "bob")
    with pytest.raises(ValueError, match="原 Project ID"):
        wall.unregister({**request, "project": other}, "admin")
    wall._change(lambda d: d["jobs"].update(job={"id": "job", "project": key, "status": "running"}))
    with pytest.raises(ValueError, match="停止"):
        wall.unregister(request, "admin")
    assert not _audit(key) and not wall.project(key, "admin").get("deleting")
    wall._change(lambda d: d["jobs"]["job"].update(status="completed"))
    assert wall.unregister(request, "admin") == {"removed": True}
    assert _audit(key) == [dict(wall_id=key, project_id="Example", actor="admin", authority="orphan_shared_admin")]
    assert not _audit(other) and wall.project(other, "bob")["project_id"] == "Other"
    assert (source / "SPEC.md").is_file()


def test_register_waits_for_parent_deletion_and_cannot_recreate_orphan(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    root, *_ = _configure_project(monkeypatch, tmp_path)
    entered = Event()
    starting = Event()
    finish = Event()
    original = project_domain.lineage_aggregate.execution_authorities

    @contextmanager
    def pause_after_guard(lineages):
        with original(lineages):
            entered.set()
            assert finish.wait(10)
            yield

    original_lock = wall.project_lifecycle_lock

    @contextmanager
    def observe_registration(parent):
        starting.set()
        with original_lock(parent):
            yield

    monkeypatch.setattr(project_domain.lineage_aggregate, "execution_authorities", pause_after_guard)
    monkeypatch.setattr(wall, "project_lifecycle_lock", observe_registration)
    # Isolate parent existence from changes to permission facts during deletion.
    monkeypatch.setattr(wall, "_require_project_change", lambda *_: None)
    with ThreadPoolExecutor(2) as pool:
        deletion = pool.submit(project_domain.delete_project, "Example", "alice")
        try:
            assert entered.wait(10)
            registration = pool.submit(_register, tmp_path / "software", "Example", "alice")
            assert starting.wait(10)
            assert not registration.done()
        finally:
            finish.set()
        assert deletion.result(timeout=15)["project_id"] == "Example"
        with pytest.raises(ValueError, match="已登记"):
            registration.result(timeout=15)
    assert all(r.get("project_id") != "Example" for r in wall._read_projects().values())


def test_wall_registrations_observe_committed_parent_rename(monkeypatch, tmp_path, permissions):
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    from contextlib import contextmanager
    from threading import Event

    from management_portal.resources import project_rename
    root = _setup(monkeypatch, tmp_path, permissions)
    monkeypatch.setattr(project_rename, "PROJECTS_ROOT", root.parent)
    monkeypatch.setattr(project_rename, "SYSTEMD_UNIT_DIRS", ())
    monkeypatch.setattr(project_rename, "SERVICE_SCRIPT_ROOTS", ())

    entered, finish = Event(), Event()
    registrations = {"Example": Event(), "New": Event()}
    lifecycle_lock = wall.project_lifecycle_lock

    @contextmanager
    def register_lock(parent):
        registrations[parent].set()
        with lifecycle_lock(parent):
            yield

    class PausedRename(project_domain.ProjectExecutionControl):
        def affected_residents(self, change):
            entered.set()
            assert finish.wait(10)
            return super().affected_residents(change)

    monkeypatch.setattr(wall, "project_lifecycle_lock", register_lock)
    with ThreadPoolExecutor(3) as pool:
        rename = pool.submit(project_rename.rename_project, "Example", "New", "alice", execution_control=PausedRename("alice"))
        try:
            assert entered.wait(10)
            attempts = {parent: pool.submit(_register, tmp_path / parent, parent, "alice")
                        for parent in registrations}
            assert all(event.wait(10) for event in registrations.values())
            completed, _ = wait(attempts.values(), timeout=0.25, return_when=FIRST_COMPLETED)
            assert not completed
        finally:
            finish.set()
        assert rename.result()["project_id"] == "New"
        with pytest.raises((PermissionError, ValueError)):
            attempts["Example"].result()
        key = attempts["New"].result()
    assert wall.project(key, "alice")["project_id"] == "New"


@pytest.mark.parametrize('entry', ['case', 'run'])
def test_scoped_wall_cleanup_uses_owner_audit_before_dependents(monkeypatch, tmp_path, permissions, entry):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    from management_portal.features.test_framework import tau_fixture_paths, tau_fixtures
    from management_portal.features.test_framework.run_cleanup import finish_run

    _setup(monkeypatch, tmp_path, permissions)
    monkeypatch.setattr(tau_fixtures, 'TAU_ACTOR', 'alice')
    case = tmp_path / 'case'
    fixture = tau_fixture_paths.prepare_content(case)
    lifecycle = LifecycleStore()
    scope = lifecycle.open(str(case), actor='alice', run_id='test-fixture-generation', case_id='case')
    other = _register(tmp_path / 'keep', 'Other', 'bob')
    with lifecycle_scope(scope, actor='alice'):
        key = _register(fixture / 'first', 'Example', 'alice')
        manual = _register(fixture / 'second', 'Example', 'alice')
    assert wall.unregister({'project': manual}, 'alice') == {'removed': True}
    # An old child registration recorded only its generic allocation. Recover
    # its live identity through WALL before releasing the parent or its files.
    from management_common.resource.lifecycle import record_allocation
    older = _register(fixture / 'older', 'Example', 'alice')
    with lifecycle_scope(scope, actor='alice'):
        record_allocation(older)
    monkeypatch.setattr(tau_fixtures, '_release_resource',
                        lambda *args: pytest.fail(f'WALL key reached generic owner: {args}'))
    if entry == 'case':
        import json
        (case / 'test-fixtures.json').write_text(json.dumps({'resources': [key, manual]}))
    report = (tau_fixtures.cleanup(case) if entry == 'case' else finish_run('test-fixture-generation'))
    receipts = {r['wall_id']: r for r in report['wall_unregister_receipts']}
    assert set(receipts) == {key, manual, older}
    for ident, proof in receipts.items():
        assert proof['registered'] is False and proof['scope_id'] == scope
        assert proof['audit_id'] and proof['authority'] == 'UpdateProject'
        assert proof['actor'] == 'alice' and proof['project_id'] == 'Example'
        assert len(_audit(ident)) == 1 and wall.test_project_absent(ident, 'alice')
    assert lifecycle.scope(scope)['state'] == 'complete' and not lifecycle.pending(scope)
    assert wall.project(other, 'bob')['project_id'] == 'Other'


def test_orphan_wall_scope_requires_scoped_admin_unregister_and_live_absence(tmp_path, monkeypatch, permissions):
    import json
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope, record_allocation
    from management_portal.features.test_framework import paths, tau_fixture_paths, tau_fixtures, tau_residents, web
    from management_portal.features.test_framework.service import TestFrameworkService as FrameworkService
    from management_portal.features.test_framework.run_cleanup import finish_run

    _setup(monkeypatch, tmp_path, permissions)
    permissions.administrator('admin')
    # The retry endpoint checks CancelTestRun in PAR, not the scheduler name.
    permissions.users('wrong', 'scheduler', category='intern')
    permissions.deny('wrong', '@portal', a='CancelTestRun')
    monkeypatch.setattr(tau_fixtures, 'TAU_ACTOR', 'alice')
    monkeypatch.setattr(paths, 'state_root', lambda: tmp_path)
    monkeypatch.setattr(tau_residents, 'TAU_ACTOR', 'alice')
    service = FrameworkService(state_root=tmp_path, launch=lambda _: pytest.fail('Campaign launch'))
    monkeypatch.setattr(web.test_framework_api, 'service', lambda: service)
    records = service.records
    group = 'module:workflow.wall'
    case_id = 'test_0123456789ab'
    selection = {'module': 'workflow.wall', 'case_id': case_id, 'runner': {'id': 'tau'}}
    run = records.create({'campaign': 'tau', 'selected': [selection], 'execution': {'groups': [
        {'module_id': 'workflow.wall', 'group_id': group, 'item_indexes': [0], 'runner': 'tau'}]}}, 'scheduler')['run_id']
    records.append_result(run, group, {'case_id': case_id, 'status': 'error',
                          'details': {'framework_cleanup': {'complete': False}}})
    records.update_group(run, group, {'status': 'error'})
    params = {'run_id': run, 'group_id': group, 'case_id': case_id}
    http = web.TestLabHttp(respond=lambda _, code, body: (code, body), read_json=lambda _: params,
                           exception_response=lambda _, exc: pytest.fail(str(exc)),
                           serve_bytes=None, unavailable_response=None)
    case = tmp_path / 'run-artifacts' / run / 'module-workflow.wall' / case_id
    content = tau_fixture_paths.prepare_content(case)
    key = _register(content, 'Example', 'alice')
    original = wall.project(key, 'alice')
    evidence = json.dumps({'project': original})
    (case / 'wall-registration.json').write_text(evidence)
    lifecycle = LifecycleStore()
    scope = lifecycle.open(str(case), actor='alice', run_id=run, case_id=case_id)
    with lifecycle_scope(scope, actor='alice'):
        record_allocation(key)
    lifecycle.request_close(scope)
    with project_registry.mutate() as registry:
        registry['projects'] = [p for p in registry['projects'] if p['id'] != 'Example']
    monkeypatch.setattr(tau_fixtures, '_release_resource',
                        lambda *args: pytest.fail(f'WALL key reached generic owner: {args}'))
    historical = b'{"complete":false,"error":"old fixture"}\n'
    from management_portal.features.test_framework.storage import save_case, case_state
    save_case(case, cleanup=json.loads(historical))
    assert http.retry_tau_team_cleanup(None, None, 'wrong')[0] == 403
    assert finish_run(run)['status'] == 'error'
    with pytest.raises(ValueError, match='orphaned_project_id'):
        tau_fixtures.cleanup(case)
    assert lifecycle.pending(scope) == [key] and content.is_dir() and not _audit(key)
    with pytest.raises(PermissionError):
        wall.unregister({'project': key, 'orphaned_project_id': 'Example'}, 'alice')
    assert wall.unregister({'project': key, 'orphaned_project_id': 'Example'}, 'admin') == {'removed': True}
    # The receipt comes from WALL. Removing a helper's local copy cannot
    # invalidate or replace the recorded project, scope or deleting actor.
    (case / 'wall-registration.json').unlink()
    # Terminal Run cleanup may have marked the allocation released first.
    # The Case must still return the original WALL audit after that transition.
    finished = finish_run(run)
    assert finished['status'] == 'complete' and finished['wall_unregister_receipts'][0]['wall_id'] == key
    code, recovery = http.retry_tau_team_cleanup(None, None, 'scheduler')
    assert code == 200, recovery
    assert http.retry_tau_team_cleanup(None, None, 'scheduler') == (code, recovery)
    assert case_state(case)['original_cleanup'] == json.loads(historical)
    assert records.get(run)['results'][0]['status'] == 'error'
    proof, = recovery['receipt']['fixtures']['wall_unregister_receipts']
    assert proof['authority'] == 'orphan_shared_admin' and proof['actor'] == 'admin'
    assert proof['audit_id'] and proof['scope_id'] == scope and proof['wall_id'] == key
    assert proof['project_id'] == 'Example' and proof['registered'] is False
    assert lifecycle.scope(scope)['state'] == 'complete' and not lifecycle.pending(scope)
    assert not content.exists() and not (case / 'wall-registration.json').exists()
    # The original report is immutable. A completed recovery can retrieve
    # the owner's proof even if the report saved no per-WALL attachment.
    archived = case_state(case)['cleanup']
    archived['fixtures'].pop('wall_unregister_receipts')
    save_case(case, cleanup=archived)
    code, retried = http.retry_tau_team_cleanup(None, None, 'scheduler')
    assert code == 200 and retried['wall_unregister_receipts'] == [proof]
    assert case_state(case)['cleanup'] == archived
