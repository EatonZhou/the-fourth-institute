"""Phase one exercises workspace policy on a fresh project in an isolated database.

:module: platform.core
"""
from pathlib import Path

from management_portal.resources.providers import project
from management_portal.resources.workspace_store import get_workspace_store
from management_portal.society_service import project_folders, resident_domain, resident_record_domain, resource_client
from management_portal.society_service.resident_runtime_domain import resident_cli_environment
from scripts.workspace_pilot_audit import audit
from tests.cases.test_resident_folder_creation_contract import (
    _append_conversation_turn, _new_session_payload, future_creation_store,
)


def test_new_project_through_member_fork(future_creation_store, monkeypatch, tmp_path):
    pid = "WorkspacePilot"
    project_root = project.PROJECTS_ROOT / pid
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: project_root)
    project.create_project({"id": pid})
    monkeypatch.setattr(resource_client, "project_roots", lambda **_: {pid: project_root})
    assert {entry.name for entry in project_root.iterdir()} == {"workspace", "agents", "knowledge_base", "summary.md"}
    assert (project_root / "summary.md").read_text().startswith(f"# {pid}\n")
    store = get_workspace_store()
    with store.database.read() as conn:
        wid = store.owned_binding(pid, project_root / "workspace", connection=conn)["workspace_id"]
    assert audit([wid])[0]["notify"] == ["all_admin_mailboxes"]
    leader = resident_domain.register_resident({**_new_session_payload("Pilot leader"), "project_id": pid}, "sample_admin")
    env = resident_cli_environment(leader)
    assert Path(env["PORTAL_PROJECT_WORKSPACE"]) == project_root / "workspace"
    _append_conversation_turn(leader["resident_id"], 0)
    child = resident_domain.create_resident_context_fork(leader["resident_id"], "sample_admin", 1)
    member = resident_record_domain.find_resident(child["resident_id"])
    member_env = resident_cli_environment(member)
    assert "PORTAL_PROJECT_WORKSPACE" not in member_env
    assert member_env["PORTAL_LINEAGE_WORKSPACE"] == env["PORTAL_LINEAGE_WORKSPACE"]
    assert member["default_cwd"] == member_env["PORTAL_RESIDENT_WORKSPACE"]
    ids = [wid, member["owned_workspace_id"], *(b["workspace_id"] for b in member["workspace_bindings"])]
    clean = audit(ids)
    assert all(not item["findings"] for item in clean), clean
    summary = project_root / "summary.md"
    saved_summary = tmp_path / "saved-summary.md"
    summary.rename(saved_summary)
    assert audit([wid])[0]["findings"] == ["missing:summary.md"]
    summary.mkdir()
    assert audit([wid])[0]["findings"] == ["unexpected:summary.md"]
    summary.rmdir()
    summary.symlink_to(saved_summary)
    assert audit([wid])[0]["findings"] == ["unexpected:summary.md"]
    summary.unlink()
    saved_summary.rename(summary)
    (project_root / "src").mkdir()
    (Path(member["default_cwd"]) / "README.md").unlink()
    changed = audit(ids)
    assert changed[0]["findings"] == ["unexpected:src"]
    assert changed[0]["notify"] == [leader["resident_id"]]
    assert changed[1]["findings"] == ["invalid:README.md"]
    assert changed[1]["notify"] == [leader["resident_id"]]


def test_capacity_counts_local_blocks_and_skips_hdd_targets(tmp_path, monkeypatch):
    from scripts import workspace_pilot_audit as pilot
    from management_portal.workspace_seed import create_workspace_folder
    from types import SimpleNamespace

    root = tmp_path / "workspace"
    create_workspace_folder(root, "Independent")
    large_file = tmp_path / "shared-data"
    large_file.write_bytes(b"x" * 65536)
    (root / "HDD" / "input").symlink_to(large_file)
    before = pilot.allocated_bytes(root)
    large_file.write_bytes(b"x" * 131072)
    assert pilot.allocated_bytes(root) == before
    wid = "workspace_000000000001"
    rid = "resident_000000000001"
    state = SimpleNamespace(all_residents=lambda: [{"resident_id": rid, "workspace_bindings": [{"workspace_id": wid}]}],
                            all_lineages=lambda: [])
    monkeypatch.setattr(pilot.resident_catalog, "get_catalog", lambda: SimpleNamespace(state_store=state))
    monkeypatch.setattr(pilot, "get_workspace_store", lambda: SimpleNamespace(
        rows=lambda ids: {wid: {"owner_id": wid, "path": str(root)}}))
    monkeypatch.setitem(pilot.WORKSPACE_QUOTAS, "Independent", (0, 0, 72))
    report, = pilot.audit([wid])
    assert report["allocated_bytes"] == before
    assert report["findings"] == ["ssd_peak_exceeded"]
    assert report["notify"] == [rid]
