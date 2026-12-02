"""Completed Provider output has the same identity in storage and the activity log.

:module: execution.persistence
:design: decision_b1ab45c4b3ec
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.execution.agent_data.data_segments import SegmentIdentityConflict
from management_portal.execution.agent_data.data_store import stable_segment_id
from management_portal.execution.backend_contracts import BackendContext
from management_portal.execution.chat.completion_service import ChatCompletionService
from management_portal.execution.event_projection import execution_outputs_from_events
from management_portal.execution.message_projection import model_message_id
from management_portal.execution.requests import build_chat_completion_request
from management_portal.execution.runtime import ExecutionRuntime, RuntimeContext
from tests.support.live_trace_support import _turn


def test_native_completion_and_rollout_replay_share_item_and_full_body():
    store, projector, request, _ = _turn("codex")
    events, captured = [], []
    execution_id = request.execution_id

    def capture(provider, session, route, event):
        projector.observe(provider=provider, backend_session_id=session, backend_route_id=route,
                          execution_id=execution_id, event=event)
        captured.append(event["params"]["item"]["id"])

    context = BackendContext(
        cancellation_requested=lambda: False, set_interrupt_target=lambda *_: None,
        provider_event_observer=capture,
        emit_event=lambda kind, details: events.append({
            "type": kind, "execution_id": execution_id, "details": details,
        }),
    )
    text = "long output " * 2000 + "end"
    item = {"type": "agentMessage", "phase": "commentary", "text": text}
    event = {"method": "item/completed", "params": {"turnId": "turn", "item": item}}

    def observe(value):
        context.observe_provider_event(value, provider="codex", backend_session_id="thread-native",
                                       backend_route_id=request.session.backend_route_id)

    observe(event)
    observe({"type": "response_item", "turn_id": "turn", "payload": {
        "type": "message", "role": "assistant", "phase": "final_answer",
        "content": [{"type": "output_text", "text": text}],
    }})
    assert captured[0] == captured[1]
    assert "id" not in item
    output, = execution_outputs_from_events(events)
    assert output["output_id"] == model_message_id(execution_id, captured[0])
    segment_id = stable_segment_id("provider-model", execution_id, captured[0])
    row = store.segment(segment_id)
    assert row["content"] == text
    assert row["metadata"]["kind"] == "commentary"
    assert "provider_observation" not in row["metadata"]
    store.project_chat_message(request.agent_id, {
        "message_id": output["output_id"], "role": "agent", "author_id": request.agent_id,
        "execution_id": execution_id, "content_parts": [{"type": "text", "text": output["text"]}],
    })
    shown, = [m for m in store.read_chat_messages(request.agent_id) if m["role"] == "agent"]
    assert shown["segment_id"] == segment_id
    assert shown["content_parts"] == [{"type": "text", "text": text}]

    with pytest.raises(SegmentIdentityConflict):
        observe({"method": "item/completed", "params": {"turnId": "turn", "item": {
            **item, "id": captured[0], "text": "different",
        }}})


def test_model_api_completion_reaches_capture_and_activity(tmp_path, monkeypatch):
    from management_portal.execution.providers.model_api import api_protocols

    adapter = Mock(name="test-protocol")
    adapter.execute.return_value = SimpleNamespace(response={}, content="API answer", structured=None)
    monkeypatch.setattr(api_protocols, "protocol_adapter", lambda _: adapter)
    registry = Mock()
    registry.get.return_value = {"default_model": "test-model"}
    runtime = ExecutionRuntime(services={"chat_completion": ChatCompletionService(registry)},
                               state_root=tmp_path / "state")
    events = []
    request = build_chat_completion_request(
        actor="sample_admin", agent_id="resident_item_test", prompt="question", provider="model-api",
    )
    runtime.execute(request, RuntimeContext(emit_event=lambda kind, data: events.append({
        "type": kind, "execution_id": request.execution_id, "details": data,
    })))
    output, = execution_outputs_from_events(events)
    item_id, = [event["details"]["id"] for event in events if event["type"] == "provider_output"]
    segment = runtime.agent_data_projector.store.segment(stable_segment_id("provider-model", request.execution_id, item_id))
    assert segment["metadata"]["message"]["message_id"] == output["output_id"]
    assert segment["content"] == output["text"] == "API answer"


def test_simultaneous_delivery_of_same_item_preserves_first_capture():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store, projector, request, _ = _turn()
    ready = Barrier(2, timeout=10)

    def capture(final):
        ready.wait()
        projector.observe_runtime_event(request.execution_id, "provider_output", {
            "id": "same-item", "text": "same content", "final": final,
        })

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(capture, [False, True]))
    segment_id = stable_segment_id("provider-model", request.execution_id, "same-item")
    assert store.segment(segment_id)["content"] == "same content"
    assert store.segment(segment_id)["metadata"]["kind"] in {"message", "final_answer"}
