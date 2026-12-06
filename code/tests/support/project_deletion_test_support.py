"""Shared test fixtures for project deletion."""

from __future__ import annotations
from pathlib import Path
from contextlib import contextmanager
import pytest
from management_portal.society_service import project_domain
from tests.support.registry_support import ProjectRegistryYaml, write_projects


def _configure_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *,
                       lineages: tuple[list[str], list[str]] = ([], [])):
    projects_root = tmp_path / "Projects"
    project_root = projects_root / "Example"
    project_root.mkdir(parents=True)
    seeds = {"agent_port/boot.md": "# Example project guide\n", "agent_port/index.md": "# agent_port index\n",
             "summary.md": "# Example\n\n## 1. Project goals\ntest project\n"}
    for relative, content in seeds.items():
        target = project_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (project_root / "notes.md").write_text("Business content that goes with the project.\n", encoding="utf-8")
    registry = ProjectRegistryYaml()
    write_projects({"schema_version": 1, "projects": [
        {"id": "Example", "path": str(project_root), "description": "test project",
         "directory": {"owner_id": "Example"}},
    ]})
    archive = tmp_path / "archive" / "project_deletions.json"
    deleted: list[str] = []

    from management_portal.society_service.lineage import lifecycle as lineage_lifecycle

    def delete_lineage(lineage_id, actor):
        deleted.append(lineage_id)
        return {"deleted_resident_ids": [lineage_id.replace("lineage_", "resident_")]}

    monkeypatch.setattr(project_domain, "PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(project_domain, "_project_lineage_ids", lambda identities: lineages)
    @contextmanager
    def prepare(lineage_id, actor):
        yield lambda: delete_lineage(lineage_id, actor)
    monkeypatch.setattr(lineage_lifecycle, "prepare_lineage_deletion", prepare)
    return project_root, registry, archive, deleted
