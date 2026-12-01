"""Current input ownership is keyed by resident handoff identity and route provenance.

:module: platform.core
"""

from management_portal.society_service.lineage import primitives, program_resident_inputs
from management_portal.society_service.graph import paths
from tests.support.lineage_program_runtime_claims_test_support import lineage_id

RESIDENT = "resident_bbbbbbbbbbbb"

def _admit(lineage_id, resident_id, message_id, source_wire_id):
    event = primitives.make_event("manual.triggered", correlation=message_id).to_dict()
    path_id = paths.begin_event(lineage_id, "event_source_aaaaaaaaaaaa", event, cause_kind="input", cause_id=message_id)
    return program_resident_inputs.register_resident_handoff(
        lineage_id, message_id=message_id, resident_id=resident_id, trigger_path_id=path_id,
        event=event, source_wire_id=source_wire_id,
    )

def test_distinct_resident_inputs_keep_distinct_owners_and_routes(lineage_id):
    left = _admit(lineage_id, RESIDENT, "message_left", "wire_left")
    right = _admit(lineage_id, "resident_cccccccccccc", "message_right", "wire_right")
    assert left["resident_id"] != right["resident_id"]
    assert left["source_wire_id"] == "wire_left"
    assert right["source_wire_id"] == "wire_right"

def test_same_resident_messages_remain_independently_addressable(lineage_id):
    first = _admit(lineage_id, RESIDENT, "message_a", "wire_a")
    second = _admit(lineage_id, RESIDENT, "message_b", "wire_b")
    assert first["step_id"] != second["step_id"]
    assert program_resident_inputs.resident_handoff(lineage_id, RESIDENT, "message_a")["step_id"] == first["step_id"]
    assert program_resident_inputs.resident_handoff(lineage_id, RESIDENT, "message_b")["step_id"] == second["step_id"]
