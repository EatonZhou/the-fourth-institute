"""Lineage creation paths share a folder and an owned Workspace (decision_6fc653d55c79).

:module: lineage.service
"""
import pytest

from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.lineage import reads as lineage_reads, storage as lineage_storage; from management_portal.society_service import principal_hierarchy_domain; from management_portal.society_service.resident import domain as resident_domain
from tests.support.isa_test_support import ACTOR, ok, reset_kernels
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401


@pytest.fixture
def creation_store(future_creation_store):
    reset_kernels()
    yield
    reset_kernels()


def assert_lineage_folder(lineage_id, project_id):
    folder = lineage_storage.lineage_folder_for_project(lineage_id, project_id)
    for name in ("workspace", "residents", "runtime"):
        assert (folder / name).is_dir()
    assert (folder / "LINEAGE.md").read_bytes() == b""
    assert lineage_id in (folder / "README.md").read_text(encoding="utf-8")
    store = get_workspace_store()
    with store.database.read() as connection:
        binding = store.owned_binding(lineage_id, folder / "workspace", connection=connection)
    assert binding is not None
    return binding["workspace_id"]


def test_explicit_creation(creation_store):
    """显式创建保留调用者说明，重试复用原 Lineage 和 Workspace。"""
    payload = {"title": "Explicit", "project_id": "project_test", "description": "Caller text"}
    first = ok("CreateLineage", payload, key="explicit")
    lineage_id = first["lineage_id"]
    workspace = assert_lineage_folder(lineage_id, "project_test")
    assert ok("CreateLineage", payload, key="explicit")["lineage_id"] == lineage_id
    assert assert_lineage_folder(lineage_id, "project_test") == workspace
    assert lineage_reads.get_lineage(lineage_id, ACTOR)["description"] == "Caller text"


def test_standalone_resident_creation(creation_store):
    """独立登记使用 Resident 名称生成说明，重试复用两项身份。"""
    payload = {"title": "Founder", "lineage_title": "Group", "project_id": "project_test", "backend": "codex"}
    first = resident_domain.register_resident(payload, ACTOR, operation_id="standalone")
    lineage_id = first["lineage_id"]
    workspace = assert_lineage_folder(lineage_id, "project_test")
    again = resident_domain.register_resident(payload, ACTOR, operation_id="standalone")
    assert again["resident_id"] == first["resident_id"]
    assert again["lineage_id"] == lineage_id
    assert assert_lineage_folder(lineage_id, "project_test") == workspace
    assert lineage_reads.get_lineage(lineage_id, ACTOR)["description"] == "Resident Lineage：Founder"


def test_auto_move_target_creation(creation_store):
    """迁出选区时自动创建目标，重试后组件仍在同一个目标里。"""
    source = ok("CreateLineage", {"title": "Source", "project_id": "project_test"}, key="source")
    source_id = source["lineage_id"]
    component = ok("ApplyLineageChanges", {"lineage_id": source_id, "operations": [{
        "op": "create", "kind": "component",
        "value": {"kind": "event_source", "config": {"event_type": "manual.triggered"}},
    }]}, key="event")["created_ids"][0]
    selection = {"lineage_id": source_id, "object_ids": [component]}
    lineage_id = ok("MoveLineageObjects", selection, key="move")["target_lineage_id"]
    workspace = assert_lineage_folder(lineage_id, "project_test")
    assert ok("MoveLineageObjects", selection, key="move")["target_lineage_id"] == lineage_id
    assert assert_lineage_folder(lineage_id, "project_test") == workspace
    target = lineage_reads.get_lineage(lineage_id, ACTOR)
    assert target["description"] == ""
    assert [item["id"] for item in target["program"]["components"]] == [component]


def test_personal_ama_creation(creation_store):
    """用户再次打开个人 AMA 时复用首次登记的私人 Lineage 和 Workspace。"""
    user = "newcomer"
    first = principal_hierarchy_domain.ensure_personal_ama(user, user)
    lineage_id = first["lineage_id"]
    workspace = assert_lineage_folder(lineage_id, "")
    again = principal_hierarchy_domain.ensure_personal_ama(user, user)
    assert again["lineage_id"] == lineage_id
    assert again["resident_id"] == first["resident_id"]
    assert assert_lineage_folder(lineage_id, "") == workspace
    assert lineage_reads.get_lineage(lineage_id, user)["description"] == ""


def test_imported_lineage_preserves_workspace_and_notes(creation_store):
    """Restoring the same seed preserves its registered identity and user files."""
    from scripts.tfi_release_initialization import initialize_imported_lineages

    result = ok("CreateLineage", {"title": "Imported", "project_id": "project_test"}, key="import")
    lid = result["lineage_id"]
    workspace_id = assert_lineage_folder(lid, "project_test")
    folder = lineage_storage.lineage_folder_for_project(lid, "project_test")
    (folder / "LINEAGE.md").write_text("retained", encoding="utf-8")
    (folder / "workspace" / "README.md").write_text("custom workspace", encoding="utf-8")
    (folder / "README.md").unlink()
    assert initialize_imported_lineages() >= 1
    assert lid in (folder / "README.md").read_text(encoding="utf-8")
    assert (folder / "LINEAGE.md").read_text(encoding="utf-8") == "retained"
    assert (folder / "workspace" / "README.md").read_text(encoding="utf-8") == "custom workspace"
    store = get_workspace_store()
    with store.database.read() as connection:
        assert store.owned_binding(lid, folder / "workspace", connection=connection)["workspace_id"] == workspace_id
