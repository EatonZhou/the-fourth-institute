"""Shared test fixtures for conversation input work."""

from __future__ import annotations
import pytest
from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.execution import execution_inputs
from management_portal.execution.appended_input_projection import materialize_delivered_input
from management_portal.execution.contracts import ExecutionInputControl
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team


def _message(identity):
    return {"message_id": identity, "role": "user", "author_id": ACTOR,
            "content_parts": [{"type": "text", "text": identity}]}


@pytest.fixture
def delivered_work(team):
    rid = team.target["resident_id"]
    repo = resident_conversation_stream.get_repository()
    store = get_agent_data_store()
    main, appended = "msg_work_head", "msg_work_append"
    eid, turn = "execution-" + "a" * 24, "provider-work-old"
    for mid in (main, appended):
        repo.append_message(rid, _message(mid))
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
