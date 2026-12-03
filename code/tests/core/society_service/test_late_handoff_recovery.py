"""Program recovery settles a handoff whose input finished long ago from the input receipt alone.

:module: platform.core
"""
import pytest

from management_portal.society_service.graph import paths
from management_portal.society_service.resident.conversation_stream import get_repository
from tests.support.canonical_domain_fixture import canonical_projection
from tests.support.lineage_program_runtime_claims_test_support import lineage_id


@pytest.mark.parametrize("end", ["completed", "cancelled", "failed"])
def test_input_ends_all_its_handoffs_even_without_the_source_actor(lineage_id, end):
    resident = "resident_aaaaaaaaaaaa"
    canonical_projection(resident, lineage_id=lineage_id)
    repository = get_repository()
    repository.set_input_state(resident, "input", "queued")
    pending = []
    for occurrence in ("first", "second"):
        event = {"id": occurrence, "type": "manual.triggered", "payload": {}, "occurred_at": "2026-10-17T00:00:00Z"}
        path = paths.begin_event(lineage_id, "source", event, cause_kind="external", cause_id=occurrence)
        pending.append(path)
        paths.admit_resident(lineage_id, resident_id=resident, message_id="input", trigger_path_id=path,
                             event=event, source_wire_id="wire")
        paths.event_settled(path, "source", occurrence)
    repository.set_input_state(resident, "input", end)
    assert [paths.get(lineage_id, path)["status"] for path in pending] == [end, end]
