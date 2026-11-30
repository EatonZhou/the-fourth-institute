"""Shared test fixtures for lineage object state."""

from __future__ import annotations
from pathlib import Path
import pytest
from management_portal.society_service.state_store import LineageDataStore
from tests.cases.society_service_test_support import (
    install_resource_boundary, publish_registered_lineage_members,
)
from tests.cases.instance_test_support import lineage_folders


LINEAGE_ID = "lineage_303030303030"


@pytest.fixture(autouse=True)
def object_resources(monkeypatch, tmp_path):
    lineage_folders(monkeypatch, tmp_path / "lineages")
    install_resource_boundary(monkeypatch)


def _definition(*, nodes: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema": "lineage-folder-v3",
        "schema_version": 1,
        "lineage_id": LINEAGE_ID,
        "lineage_membership": "formal",
        "project_id": "",
        "title": "Object state",
        "description": "",
        "leader_resident_id": "",
        "nodes": nodes,
        "program": {"components": [], "wires": []},
        "revision": 1,
        "layout_revision": 0,
        "created_at": "2026-09-01T00:00:00Z",
        "updated_at": "2026-09-01T00:00:00Z",
        "graph_updated_at": "2026-09-01T00:00:00Z",
        "layout_updated_at": "",
        "created_by": "sample_admin",
    }


def _store(
    tmp_path: Path,
    *,
    nodes: list[dict[str, object]] | None = None,
) -> LineageDataStore:
    store = LineageDataStore()
    if nodes is None:
        nodes = [
            {"id": "resident_111111111111", "x": 1, "y": 2},
            {"id": "resident_222222222222", "x": 3, "y": 4},
        ]
    store.put_lineage_definition(
        LINEAGE_ID,
        _definition(nodes=[]),
        {
            "schema": "tfi.lineage-runtime-state.v1",
            "lineage_id": LINEAGE_ID,
            "runtime_revision": 0,
        },
    )
    publish_registered_lineage_members(_definition(nodes=nodes), actor="sample_admin")
    store.put_lineage_definition(
        LINEAGE_ID,
        _definition(nodes=nodes),
        store.lineage_snapshot(LINEAGE_ID)[1],
    )
    # Formal membership materializes canonical graph nodes before the explicit
    # definition write. Establish the fixture's authored starting layout while
    # preserving the Lineage-wide layout revision.
    def set_initial_layout(connection: object) -> None:
        for node in nodes:
            connection.execute(
                'UPDATE lineage_layout_positions SET x=%s, y=%s WHERE lineage_id=%s AND object_id=%s',
                (node.get("x", 0), node.get("y", 0), LINEAGE_ID, node["id"]),
            )

    store.database.write(set_initial_layout)
    return store
