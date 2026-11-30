"""Shared fixtures and builders for lineage catalogs."""

from __future__ import annotations




LINEAGE_ID = "lineage_111111111111"


def _lineage_definition(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": "lineage-folder-v3",
        "schema_version": 1,
        "lineage_id": LINEAGE_ID,
        "lineage_membership": "formal",
        "project_id": "",
        "title": "Catalog test",
        "description": "",
        "leader_resident_id": "",
        "nodes": [],
        "program": {"schema": "tfi.hatg-program.v2", "components": [], "wires": []},
        "revision": 0,
        "layout_revision": 0,
        "created_at": "2026-08-16T00:00:00Z",
        "updated_at": "2026-08-16T00:00:00Z",
        "graph_updated_at": "2026-08-16T00:00:00Z",
        "layout_updated_at": "2026-08-16T00:00:00Z",
        "created_by": "sample_admin",
    }
    payload.update(overrides)
    payload.setdefault("principal_hierarchy", {"level": "lineage", "scope_id": payload["project_id"]})
    return payload


def _record(resident_id: str, *, lineage_id: str = LINEAGE_ID) -> dict[str, object]:
    from management_portal.society_service.lineage.locations import lineage_folder
    lineage_path = lineage_folder(lineage_id)
    workspace_path = lineage_path / "residents" / resident_id / "workspace"
    workspace_id = "workspace_" + resident_id.removeprefix("resident_")
    return {
        "schema": "tfi.resident.v6",
        "resident_id": resident_id,
        "lineage_id": lineage_id,
        "backend": "codex",
        "registration_state": "ready",
        "folder_schema": "lineage-folder-v3",
        "title": resident_id,
        "workspace_path": str(lineage_path),
        "owned_workspace_id": workspace_id,
        "default_cwd": str(workspace_path),
        "owned_workspace": {
            "workspace_id": workspace_id,
            "path": str(workspace_path),
        },
        "workspace_bindings": [],
    }
