"""Shared test fixtures for lineage program runtime claims."""

from __future__ import annotations
import pytest
from management_portal.society_service import state_store
from tests.support.execution_layer_test_support import bind_test_execution_owner


LINEAGE_ID = "lineage_aaaaaaaaaaaa"


@pytest.fixture()
def lineage_id(tmp_path, monkeypatch, request) -> str:
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    state_store.get_lineage_data_store().put_lineage_definition(
        LINEAGE_ID,
        {
            "schema": "tfi.lineage.v1",
            "schema_version": 1,
            "lineage_id": LINEAGE_ID,
            "title": "Program runtime unit test",
            "nodes": [],
            "edges": [],
            "program": {},
        },
        {
            "schema": "tfi.lineage-runtime.v1",
            "lineage_id": LINEAGE_ID,
        },
    )
    return LINEAGE_ID


def _event(index: int) -> dict:
    from management_portal.society_service.graph import paths as trigger_paths
    event = {"id": f"event_{index}", "type": "manual.triggered",
             "occurred_at": "2026-10-14T00:00:00Z", "payload": {"index": index}}
    event["payload"]["trigger_path_id"] = trigger_paths.begin_event(
        LINEAGE_ID, "event_source_pending", event, cause_kind="input", cause_id=f"message_{index}")
    return event
