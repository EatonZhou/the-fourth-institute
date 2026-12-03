"""Internal format labels do not decide whether current evidence is usable.

:module: operations.runtime
"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.execution.context.seed import context_seed
from management_portal.society_service.lineage.state_domains import validate_runtime_state
from management_portal.society_service.resident_context.evidence import project_conversation_messages
from management_portal.society_service.resident.conversation_records import conversation_event_notification, STATE_CHANGED


@pytest.fixture(params=[{}, {"schema": None}, {"schema": "renamed-format"}, {"schema": {"note": "writer"}}])
def label(request):
    return deepcopy(request.param)


def test_context_references_keep_their_identity_without_a_format_gate(label):
    seed = {**label, "segments": [{"segment_id": "segment_a"}], "prompt": "frozen context"}
    before = deepcopy(seed)
    request = SimpleNamespace(metadata={"fork_context_input": seed})
    restored = context_seed(request)
    assert restored["segments"] == seed["segments"] and restored["prompt"] == "frozen context"
    assert seed == before
    for segments in [[{}], [{"segment_id": "segment_a"}] * 2]:
        request.metadata = {"fork_context_input": {**seed, "segments": segments}}
        with pytest.raises(ValueError, match="Segment"):
            context_seed(request)


def test_runtime_snapshot_keeps_revision_and_graph_identity_guards(label):
    state = {**label, "lineage_id": "lineage_aaaaaaaaaaaa", "runtime_revision": 4,
             "nodes": {}, "edges": {}}
    definition = {"lineage_id": state["lineage_id"], "nodes": []}
    assert validate_runtime_state(state, definition=definition) == state
    for invalid in [{"runtime_revision": -1}, {"runtime_revision": True}, {"nodes": []},
                    {"lineage_id": "lineage_bbbbbbbbbbbb"}]:
        with pytest.raises(ValueError):
            validate_runtime_state({**state, **invalid}, definition=definition)


def test_conversation_evidence_still_requires_completed_input_and_known_reply(label):
    payload = {**label, "messages": [
        {"message_id": "msg_a", "role": "user", "content_parts": [{"type": "text", "text": "request"}]},
        {"message_id": "msg_b", "role": "agent", "reply_to_message_id": "msg_a",
         "content_parts": [{"type": "text", "text": "result"}]},
    ], "input_states": [{"message_id": "msg_a", "state": "completed", "reply_message_ids": ["msg_b"]}]}
    payload["messages"].insert(1, {"message_id": "earlier", "role": "agent", "reply_to_message_id": "msg_a",
                                   "kind": "final_answer", "content_parts": [{"type": "text", "text": "early"}]})
    payload["messages"][-1]["kind"] = "commentary"
    payload["input_states"][0]["reply_message_ids"].append("earlier")
    before = deepcopy(payload)
    output = project_conversation_messages(payload)
    assert [item["content"] for item in output] == ["request", "result"]
    from management_portal.society_service.resident_context.evidence import project_summary_evidence
    early = {**output[-1], "id": "earlier", "kind": "final_answer", "content": "early"}
    late = {**output[-1], "kind": "commentary"}
    evidence = project_summary_evidence([output[0], early, late])
    assert evidence["stable_messages"] == [output[0], late]
    assert payload == before
    with pytest.raises(ValueError, match="arrays"):
        project_conversation_messages({**payload, "input_states": {}})
    with pytest.raises(ValueError, match="input state"):
        project_conversation_messages({**payload, "input_states": [
            {"message_id": "msg_a", "state": "unrecognized", "reply_message_ids": ["msg_b"]}]})


def test_bounded_event_preserves_cursor_and_does_not_copy_large_payload(label):
    event = {**label, "resident_id": "resident_aaaaaaaaaaaa", "cursor": 17,
             "event_type": STATE_CHANGED, "payload": {"private": "large body"}}
    before = deepcopy(event)
    notification = conversation_event_notification(event)
    assert notification["resident_id"] == event["resident_id"]
    assert notification["cursor"] == 17 and notification["payload_omitted"] is True
    assert "payload" not in notification and event == before
    for key, value in label.items():
        assert notification[key] == value


def test_completion_keeps_recorded_transport_without_a_label(label):
    from management_portal.execution.chat.completion_service import ChatCompletionService

    transport = {**label, "phase": "reading_response_body", "outcome": "completed",
                 "started_at": "2026-11-29T00:00:00Z", "finished_at": "2026-11-29T00:00:01Z"}
    context = SimpleNamespace(emit=Mock())
    result = ChatCompletionService(SimpleNamespace())._result(
        context, "fixture", "model", {"usage": {"completion_tokens": 3}}, "answer", transport)
    assert result.output["provider_transport"] == transport
    assert result.usage["completion_tokens"] == 3
    assert context.emit.call_args.args[1]["request_timing"]["finished_at"] == transport["finished_at"]
