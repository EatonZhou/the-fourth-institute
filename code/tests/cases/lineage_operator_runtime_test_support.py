"""Shared test fixtures for lineage operator runtime."""

from __future__ import annotations
import pytest
from management_portal.society_service import state_store


LINEAGE_ID = "lineage_aaaaaaaaaaaa"


OPERATOR_ID = "reducer_aaaaaaaaaaaa"


EXECUTOR_ID = "resident_aaaaaaaaaaaa"


TARGET_ID = "resident_bbbbbbbbbbbb"


@pytest.fixture()
def lineage_id() -> str:
    state_store.get_lineage_data_store().put_lineage_definition(
        LINEAGE_ID,
        {
            "schema": "tfi.lineage.v1",
            "schema_version": 1,
            "lineage_id": LINEAGE_ID,
            "title": "Operator runtime unit test",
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


def _invocation(message_id: str, event_id: str) -> dict:
    return {
        "message_id": message_id,
        "operator_id": OPERATOR_ID,
        "executor_resident_id": EXECUTOR_ID,
        "event": {
            "id": event_id,
            "type": "resident.work_finished",
            "subject_resident_id": TARGET_ID,
            "occurred_at": "2026-07-29T12:00:00Z",
            "payload": {"message_id": "message_target"},
            "identity": {},
        },
        "source_wire_ids": ["wire_input"],
    }
