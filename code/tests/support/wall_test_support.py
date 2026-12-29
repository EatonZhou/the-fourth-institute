"""Shared test fixtures for wall."""

from __future__ import annotations
import pytest
from management_portal.features.wall import backend as wall


@pytest.fixture
def wall_project(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from management_portal import society_service
    from management_portal.workbench import native
    def binding(name, options, backend, *, create_role=False):
        assert name == "wall"
        assert create_role is True
        scope = options["resident_scope"]
        assert scope.startswith(("wall-discussion:portal:", "wall-work:portal:"))
        if scope.startswith("wall-discussion:"):
            return {"resident_id": "resident_111111111111", "lineage_id": "lineage_111111111111"}
        return {"resident_id": "resident_0123456789ab", "lineage_id": "lineage_0123456789ab"}
    monkeypatch.setattr(native, "binding", binding)
    from management_portal.society_service.workflow.lineage_workflows import WorkflowBindings
    monkeypatch.setattr(WorkflowBindings, "install", lambda self, **kwargs: {key: kwargs[key] for key in ("lineage_id", "resident_id")})

    root = tmp_path / "repo"
    root.mkdir()
    (root / "SPEC.md").write_text("# Spec\n[Design](design.md)\n", encoding="utf-8")
    (root / "IMPROVE.md").write_text("# Improve\n[Plan](plan.md)\n\n[Keep](keep.md)\n", encoding="utf-8")
    (root / "design.md").write_text("# Design\n## 设计点\n- **Existing**. The feature.\n", encoding="utf-8")
    (root / "plan.md").write_text("# Improve\n\nMake it useful.\n\n## 完整方案\n- Keep the context with this improvement.\n", encoding="utf-8")
    (root / "keep.md").write_text("# Keep\n\nAnother significant change.\n", encoding="utf-8")
    from management_portal.resources import project_registry
    with project_registry.mutate() as registry:
        if not any(row["id"] == "AI员工" for row in registry["projects"]):
            registry["projects"].append({"id": "AI员工", "directory": {"owner_id": "AI员工"}, "path": str(root)})
    monkeypatch.setattr(wall, "portal_project_ids", lambda: ["AI员工"])
    monkeypatch.setenv("WALL_PORTAL_ROOT", str(root))
    monkeypatch.setattr(wall, "WALL_LOCK_ROOT", tmp_path / "wall-locks")
    wall._CACHE.clear()
    class Access:
        def user(self, actor):
            return {"portal_admin": actor == "owner"}
        def is_active(self, actor):
            return bool(actor and actor != "outsider")
    monkeypatch.setattr(wall, "get_portal_access_store", lambda: Access())
    from management_common.tasks import store as business_tasks_store
    business_tasks_store.install()
    monkeypatch.setattr(society_service, "get_society_service", lambda: SimpleNamespace(resident=SimpleNamespace(
        get_resident_states=lambda resident_ids, actor: {"items": []},
    )))
    return root
