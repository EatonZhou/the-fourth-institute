"""Shared test fixtures for conversation input work."""

from __future__ import annotations
import pytest
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.execution import execution_inputs
from management_portal.execution.appended_input_projection import materialize_delivered_input
from management_portal.execution.contracts import ExecutionInputControl
from management_portal.society_service.family.relay_ledger import record_relay_link
from management_portal.society_service.family.relay_marks import relay_mark
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident import lineage as resident_lineage
from management_portal.society_service.resident import record_domain as resident_record_domain
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.family_test_support import set_test_members
from tests.support.team_workflow_test_support import team


def _message(identity, business_ref=""):
    return {"message_id": identity, "role": "user", "author_id": ACTOR,
            "content_parts": [{"type": "text", "text": identity}],
            **({"business_ref": business_ref} if business_ref else {})}


@pytest.fixture
def delivered_work(team):
    return _delivered_work(team, {})


@pytest.fixture
def relayed_work(team):
    """``relayed_work({"head": request, "append": request})``: the same work, relayed from a Family facade.

    ``team.source`` becomes the facade of a Family whose member is the target.
    The Router delivers each member input with the facade request's relay mark
    and records the ledger link; both are written here.
    """
    facade_id = resident_lineage.resident_id(team.source)
    set_test_members(facade_id, [team.target["resident_id"]])
    team.source = resident_record_domain.find_resident(facade_id)

    def build(requests):
        work = _delivered_work(team, {key: relay_mark(facade_id, request) for key, request in requests.items()})
        for key, request in requests.items():
            record_relay_link(team.source, request, work[0], work[3] if key == "head" else work[4])
        return work
    return build


def _delivered_work(team, marks):
    rid = team.target["resident_id"]
    repo = resident_conversation_stream.get_repository()
    store = get_agent_data_store()
    main, appended = "msg_work_head", "msg_work_append"
    eid, turn = "execution-" + "a" * 24, "provider-work-old"
    for key, mid in (("head", main), ("append", appended)):
        repo.append_message(rid, _message(mid, marks.get(key, "")))
        repo.set_input_state(rid, mid, "queued")
    store.begin_execution(execution_id=eid, agent_id=rid, actor_ref=ACTOR,
                          provider="codex", started_at="2026-10-01T00:00:00Z")
    execution_inputs.attach(store, eid, [{"message_id": main, "role": "primary"}])
    session = store.ensure_provider_session(provider="codex", backend_route_id="zero",
        backend_session_id="work-context", agent_id=rid, actor_ref=ACTOR)
    store.bind_execution_provider_session(eid, provider_session_ref=session["provider_session_ref"])
    store.record_input_acceptance(eid, agent_id=rid, provider_turn_id=turn)
    source = store.chat_message_provenance(rid, appended)["segment_id"]
    control = ExecutionInputControl.new(execution_id=eid, actor=ACTOR,
        expected_turn_id=turn, source_segment_id=source, input=[{"type": "text", "text": "append"}])
    materialize_delivered_input(store, {**control.to_payload(), "status": "delivered",
                                       "updated_at": "2026-10-01T00:00:01Z"})
    repo.set_input_state(rid, appended, "completed", updated_at="2026-10-01T00:00:02Z")
    return rid, repo, store, main, appended, eid, turn
