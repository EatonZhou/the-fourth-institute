"""Shared test fixtures for agent conversation index backend."""

from __future__ import annotations
from management_portal.society_service import state_store
from tests.support.society_service_test_support import publish_registered_lineage_members


def _lineage_definition(lineage_id: str, nodes: list[dict]) -> dict:
    timestamp = "2026-08-16T00:00:00Z"
    return {
        "schema": "lineage-folder-v3",
        "schema_version": 1,
        "lineage_id": lineage_id,
        "lineage_membership": "formal",
        "project_id": "",
        "title": "Conversation index fixture",
        "description": "",
        "leader_resident_id": "",
        "nodes": nodes,
        "program": {"components": [], "wires": []},
        "revision": 0,
        "layout_revision": 0,
        "created_at": timestamp,
        "updated_at": timestamp,
        "graph_updated_at": timestamp,
        "layout_updated_at": timestamp,
        "created_by": "sample_admin",
    }


def _register_protocol_resident(resident_id: str) -> None:
    lineage_id = f"lineage_{resident_id.removeprefix('resident_')}"
    store = state_store.get_lineage_data_store()
    store.put_lineage_definition(lineage_id, _lineage_definition(lineage_id, []), {})
    publish_registered_lineage_members({
        "lineage_id": lineage_id,
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": "2026-08-01T00:00:00Z",
        "nodes": [{"id": resident_id, "title": resident_id}],
    })
