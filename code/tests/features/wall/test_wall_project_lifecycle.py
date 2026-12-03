"""WALL registration ownership through parent deletion and historical orphan recovery.

:module: workflow.wall
:design: decision_06defc47e960, decision_4648f7fa3295
"""
import pytest

from management_portal.features.wall import backend as wall
from management_portal.features.wall import store
from management_portal.hatg.contracts import InstructionError
from management_portal.resources import project_registry
from management_portal.resources.registry_store import get_registry_store
from management_portal.society_service import project_domain
from tests.support.permission_test_support import Fact, permissions
from tests.support.project_deletion_test_support import _configure_project


def _register(root, parent, actor):
    root.mkdir(exist_ok=True)
    (root / "SPEC.md").write_text("# keep\n")
    return wall.register({"root": str(root), "project_id": parent}, actor)["project"]["id"]


def _audit(key):
    with store.database().read() as db:
        return [dict(row) for row in db.execute(
            "SELECT wall_id, project_id, actor, authority FROM wall_unregister_audit WHERE wall_id=%s", (key,),
        )]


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
    assert get_registry_store().get("project_deletions", "Example") is None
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
