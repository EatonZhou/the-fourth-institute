"""Shared test fixtures for appended input projection."""

import pytest
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.contracts import ExecutionInputControl


@pytest.fixture
def delivered_input(tmp_path):
    store = AgentDataStore()
    agent_id = "resident_111111111111"
    execution_id = "execution-" + "a" * 24
    turn_id = "01a00000-0000-7000-8000-000000000111"
    session = store.ensure_provider_session(
        provider="codex", backend_route_id="zero", backend_session_id="thread-appended",
        agent_id=agent_id, actor_ref="sample_admin",
    )
    store.begin_execution(execution_id=execution_id, agent_id=agent_id, actor_ref="sample_admin",
                          provider="codex", started_at="2026-09-11T00:00:00Z")
    store.bind_execution_provider_session(execution_id, provider_session_ref=session["provider_session_ref"])
    store.record_input_acceptance(execution_id, agent_id=agent_id, provider_turn_id=turn_id)
    initial = store.put_segment(segment_type="input", content="initial Provider input", execution_id=execution_id,
                                metadata={"role": "user"}, created_by_agent_id=agent_id)
    store.append_agent_segments(agent_id, [initial], actor_ref='sample_admin')
    message_id = "msg_" + "b" * 32
    store.display_chat_message(agent_id, {
        "message_id": message_id, "role": "user", "author_id": "sample_admin",
        "content_parts": [{"type": "text", "text": "display only"}], "created_at": "2026-09-11T00:00:01Z",
    })
    source = store.chat_message_provenance(agent_id, message_id)["segment_id"]
    control = ExecutionInputControl.new(
        execution_id=execution_id, actor="sample_admin", expected_turn_id=turn_id,
        source_segment_id=source, input=[{"type": "text", "text": "actual delivered Provider input"}],
    )
    receipt = {**control.to_payload(), "status": "delivered", "updated_at": "2026-09-11T00:00:02Z"}
    return store, agent_id, message_id, session, receipt
