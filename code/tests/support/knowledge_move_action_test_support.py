"""Shared test fixtures for knowledge move action."""

from pathlib import Path
import pytest
from knowledge_board_lan import knowledge_backend, knowledge_source, knowledge_details
from management_portal.workbench.integration.resource_index_backend import ResourceIndexService
from management_portal.resources.resource_index_knowledge import ProjectKnowledgeAdapter, SkillPackageAdapter
from management_portal.workbench.integration.resource_index_registries import ProjectRegistryAdapter
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.resources import ResourceService, isa
from management_portal.resources.directory.registrations import register_owned
from management_portal.resources.providers import knowledge
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.registry_support import write_projects
from tests.support.knowledge_versioning_test_support import _markdown, KNOWLEDGE_ID


ACTOR = "resident_0123456789ab"


@pytest.fixture
def move_service(tmp_path, monkeypatch, permissions):
    projects = [{"id": name, "path": str(tmp_path / name), "status": "active", "tags": []}
                for name in ("AlignMe", "Destination", "Home")]
    for entry in projects:
        Path(entry["path"]).mkdir()
    write_projects({"projects": projects})
    permissions.place(*(Fact("project", p["id"]) for p in projects),
                      Fact("lineage", "lineage_0123456789ab", {"project": "Home"}),
                      Fact("resident", ACTOR, {"lineage": "lineage_0123456789ab"}))
    monkeypatch.setattr(knowledge_backend, "_parse_projects_yaml", lambda: projects)
    monkeypatch.setattr(knowledge_source, "_parse_projects_yaml", lambda: projects)
    adapter = ProjectKnowledgeAdapter()
    project_adapter = ProjectRegistryAdapter()
    store = IndexStore()
    store.publish_snapshot(adapter.name, [], {})
    store.publish_snapshot(project_adapter.name, [project_adapter.project_record("project", p) for p in projects], {})
    index = ResourceIndexService(store=store, adapters=[adapter, project_adapter, SkillPackageAdapter()], start_worker=False)
    index.adapter_layer._on_projection_changed = None
    service = ResourceService(index_provider=index, resolver_loader=knowledge.install_resolver)
    for module in (knowledge_backend, knowledge_source, knowledge_details):
        monkeypatch.setattr(module, "get_resource_service", lambda: service)
    from management_portal import resources
    from skill_board_lan import skill_backend
    monkeypatch.setattr(resources, "get_resource_service", lambda: service)
    monkeypatch.setattr(skill_backend, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(isa, "_service", lambda: service)
    records, items = [], []
    for i in range(17):
        rid = f"thinking_{i:012x}"
        primary = tmp_path / "AlignMe" / "knowledge_base" / "thinking" / (rid + ".md")
        primary.parent.mkdir(parents=True, exist_ok=True)
        primary.write_text(_markdown().replace(KNOWLEDGE_ID, rid))
        companion = primary.parent / rid
        companion.mkdir()
        (companion / "image.png").write_bytes(b"test image bytes")
        register_owned("knowledge", rid, [primary, companion])
        permissions.place(Fact("thinking", rid, {"project": "AlignMe"}))
        records.append({"resource_id": rid, "resource_type": "thinking", "path": str(primary), "project": "AlignMe"})
        items.append({"resource_id": rid, "expected_version": 3})
    index.project_relocated(records)
    yield service, index, items, records
    index.adapter_layer.stop()
