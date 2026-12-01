"""Resident completion is tracked through immutable trigger-path input handoffs.

:module: platform.core
"""

from management_portal.society_service.lineage import primitives, program_resident_inputs
from management_portal.society_service.graph import paths
from tests.support.lineage_program_runtime_claims_test_support import lineage_id

RESIDENT = "resident_bbbbbbbbbbbb"

def _handoff(lineage_id, message_id):
    event = primitives.make_event("manual.triggered", correlation=message_id).to_dict()
    path_id = paths.begin_event(lineage_id, "event_source_aaaaaaaaaaaa", event, cause_kind="input", cause_id=message_id)
    return program_resident_inputs.register_resident_handoff(
        lineage_id, message_id=message_id, resident_id=RESIDENT, trigger_path_id=path_id,
        event=event, source_wire_id="wire_aaaaaaaaaaaa",
    )

def test_handoff_is_readable_by_exact_lineage_resident_and_message(lineage_id):
    row = _handoff(lineage_id, "message_first")
    assert row["resident_id"] == RESIDENT and row["message_id"] == "message_first"
    assert program_resident_inputs.resident_handoff(lineage_id, RESIDENT, "message_first")["step_id"] == row["step_id"]
    assert program_resident_inputs.resident_handoff(lineage_id, RESIDENT, "message_other") is None

def test_settlement_is_terminal_and_replay_does_not_reopen_handoff(lineage_id):
    row = _handoff(lineage_id, "message_terminal")
    settled = program_resident_inputs.settle_resident_handoffs(
        lineage_id, message_id="message_terminal", resident_id=RESIDENT, status="cancelled",
        completed_at="2026-12-01T00:00:00Z",
    )
    assert settled and all(item["status"] == "cancelled" for item in settled)
    replay = program_resident_inputs.resident_handoff(lineage_id, RESIDENT, "message_terminal")
    assert replay["step_id"] == row["step_id"] and replay["status"] == "cancelled"
