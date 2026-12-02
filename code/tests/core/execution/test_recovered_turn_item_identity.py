"""Native item identities survive handoff and replay.

:module: execution.persistence
:importance: P1
:design: decision_b1ab45c4b3ec
"""
from __future__ import annotations

import pytest

from management_portal.execution.agent_data.data_projection import AgentDataProjector
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.native.socket_backend import NativeTurnRun
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.session.manager import RuntimeSession


def _item_event(item: dict) -> dict:
    return {"method": "item/completed", "params": {"turnId": "job_a", "item": item}}


def test_request_key_scopes_counted_item_ids_only() -> None:
    """Socket delivery preserves opaque item IDs even with a turn prefix."""
    from unittest.mock import Mock

    run = object.__new__(NativeTurnRun)
    run.backend = Mock(marks_answer_phases=True)
    run._deliver = Mock()
    event = _item_event({"id": "job_a:1:text:0", "type": "agentMessage", "text": "A"})
    child = {"method": "subagent/event", "params": {"traceKey": "spawn", "event": event}}
    for original in (event, child):
        run.observe_event(original)
        run._deliver.assert_called_with(original)


def _begin(store: AgentDataStore, agent_id: str) -> tuple[AgentDataProjector, ExecutionRequest]:
    request = ExecutionRequest.new(
        actor="sample_admin",
        prompt="continue",
        service_type="agent_session",
        provider="claude",
        operation="turn",
        agent_id=agent_id,
        correlation_id="job_a",
        session=SessionOptions(
            mode="persistent",
            binding_id=f"resident:{agent_id}",
            backend_route_id="claude_one",
        ),
    )
    session = RuntimeSession(
        mode="persistent",
        binding_id=request.session.binding_id,
        backend_session_id="claude_session_recovered",
        backend_route_id="claude_one",
        is_new_backend_session=False,
    )
    projector = AgentDataProjector(store)
    projector.begin(request, session)
    projector.observe_invocation(
        request.execution_id,
        BackendInvocation(
            request=request,
            session=session,
            user_prompt=request.prompt,
            system_context="",
            attach_system_context=False,
            is_new_backend_session=False,
        ),
        [],
    )
    return projector, request


def test_second_request_of_a_recovered_turn_records_new_messages() -> None:
    """Replayed items keep their identities; new items use their own IDs."""
    store = AgentDataStore()
    agent_id = "resident_recovered_turn"
    projector, request = _begin(store, agent_id)

    def observe(event: dict) -> None:
        projector.observe(
            provider="claude",
            backend_route_id="claude_one",
            backend_session_id="claude_session_recovered",
            execution_id=request.execution_id,
            event=event,
        )
        from management_portal.execution.agent_data.data_store import stable_segment_id
        from tests.support.agent_data_projection_test_support import _deliver_captured_message
        item = event.get("params", {}).get("item", {})
        if item.get("type") == "agentMessage":
            _deliver_captured_message(store, agent_id, stable_segment_id(
                "provider-model", request.execution_id, item["id"],
            ))

    first = {"id": "job_a:1:text:0", "type": "agentMessage", "phase": "commentary",
             "text": "Checking the Codex compaction path first."}
    thinking = {"id": "job_a:1:thinking:0", "type": "thinking", "thinking": "Plan A.", "signature": "s1"}
    for item in (first, thinking):
        observe(_item_event(item))
        observe(_item_event(item))
    for item in (
        {**first, "id": "second:0", "text": "Resuming: reading the test results."},
        {**thinking, "id": "second:1", "thinking": "Plan after recovery.", "signature": "s2"},
    ):
        observe(_item_event(item))

    contents = [
        store.segment(segment_id)["content"]
        for segment_id in store.sequence_segment_ids(store.trace_sequence_id(agent_id))
        if store.segment(segment_id)["segment_type"] == "model"
    ]
    assert "Checking the Codex compaction path first." in contents
    assert "Resuming: reading the test results." in contents
    assert len([item for item in contents if isinstance(item, dict)]) == 2

    # A real replay with changed content under one request is still rejected.
    with pytest.raises(ValueError, match="immutable content"):
        observe(_item_event({**thinking, "thinking": "changed", "signature": "s3"}))
