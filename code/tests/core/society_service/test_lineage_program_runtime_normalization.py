""":design: decision_71aa039e3211

:module: operations.runtime
"""
import pytest

from management_portal.society_service.lineage import program_runtime as runtime
from management_portal.society_service import program_work_storage as work
from management_portal.society_service.coordinator import LineageCoordinator
from management_portal.society_service.state_store import get_lineage_data_store


LINEAGE = "lineage_aabbccddeeff"


@pytest.mark.parametrize("marker", [None, "5", "6", "unrelated"])
def test_runtime_reads_stored_fields_and_only_normalizes_touched_writes(marker):
    store = get_lineage_data_store()
    store.put_lineage_definition(LINEAGE, {
        "lineage_id": LINEAGE, "title": "Runtime normalization",
        "nodes": [], "edges": [], "program": {},
    }, {"lineage_id": LINEAGE})
    database = store.database
    if marker is not None:
        database.write(lambda conn: conn.execute(
            "INSERT INTO lineage_meta(key,value) VALUES ('program_runtime_normalization',%s)", (marker,)))
    source = {"consumed_cursors": ["one", "one"]}
    held = {"cursor": "held", "claim_token": "original", "owner_recovery_checked": True,
            "recovery_blocked": {"reason": "manual_recovery"}}
    with work.transaction(database, LINEAGE) as state:
        state["event_sources"] = {"source": source}
        state["event_wires"] = {"wire": {"pending_events": [held]}}
    assert runtime.read_runtime(LINEAGE)["event_sources"]["source"] == source
    assert runtime._read_object(LINEAGE, "event_sources", "source") == source
    with runtime._runtime_transaction(LINEAGE) as state:
        state["event_sources"]["new"] = {"consumed_cursors": ["two", "two"]}
    snapshot = runtime.read_runtime(LINEAGE)
    assert snapshot["event_sources"] == {"source": source, "new": {"consumed_cursors": ["two"]}}
    assert snapshot["event_wires"]["wire"]["pending_events"] == [held]


def test_coordinator_starts_recovery_and_template_sync_without_runtime_rebuild(monkeypatch):
    coordinator = LineageCoordinator(
        resume_residents=lambda: {}, resume_resident=lambda _: {}, reconcile_all=lambda: {},
        reconcile_lineage=lambda _: {}, sync_templates=lambda: {},
    )
    submitted = []
    monkeypatch.setattr(coordinator, "_submit", lambda key, fn: submitted.append(key))
    coordinator._stop.set()
    coordinator._run()
    assert set(submitted) == {("maintenance", name) for name in
                              ("recover", "reconcile", "housekeeping", "template-sync")}
