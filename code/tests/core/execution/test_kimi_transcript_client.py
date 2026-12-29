"""
:module: platform.core
"""
import base64
import json
from email.message import Message
from io import BytesIO
from unittest.mock import Mock

import pytest

from management_portal.execution.providers.kimi_transcript_client import KimiTranscriptClient, TurnItems
from management_portal.execution.providers.kimi_live_events import KimiLiveItems
from management_portal.execution.providers.kimi import tool_media
from management_portal.execution.native.tool_events import NativeToolEventTranslator


@pytest.mark.parametrize("protocol", ["transcript", "live"])
def test_read_media_tool_image_survives_capture_and_replay(monkeypatch, protocol):
    """ReadMediaFile carries a session reference, including in completed snapshots."""
    from PIL import Image
    from management_portal.execution.providers.codex.history import _tool_output

    response = BytesIO()
    Image.new("RGB", (2, 3)).save(response, format="PNG")
    expected = "data:image/png;base64," + base64.b64encode(response.getvalue()).decode()
    response.seek(0)
    response.headers = Message()
    response.headers["Content-Type"] = "image/png"
    fetch = Mock(return_value=response)
    monkeypatch.setattr(tool_media, "urlopen", fetch)
    events = []
    base_url = "http://localhost/api/v1"
    image = ({"type": "image", "source": {"kind": "session_media", "file_id": "file-1"}}
             if protocol == "transcript" else {"type": "image_url", "imageUrl": {"url": "kimi-file://file-1"}})
    parts = [{"type": "text", "text": "before"}, image, {"type": "text", "text": "after"}]
    if protocol == "transcript":
        items = TurnItems("s", "p", events.append, base_url=base_url)
        frame = {"kind": "tool", "frameId": "1", "toolCallId": "t", "name": "ReadMediaFile",
                 "state": "running", "output": parts}
        turn = {"steps": [{"state": "running", "frames": [frame]}]}
        items.render(turn)
        fetch.assert_not_called()
        frame["state"] = "done"
        items.render(turn)
        items.render(turn)
    else:
        live = KimiLiveItems("s", events.append, prompt_id="p", base_url=base_url)
        live.observe({"type": "tool.call.started", "session_id": "s",
                      "payload": {"toolCallId": "t", "name": "ReadMediaFile"}})
        live.observe({"type": "tool.result", "session_id": "s",
                      "payload": {"toolCallId": "t", "output": parts}})
    fetch.assert_called_once_with(base_url + "/sessions/s/media/file-1", timeout=5, follow_redirects=False)
    assert [event["method"] for event in events] == ["item/started", "item/completed"]
    output = events[-1]["params"]["item"]["output"]
    assert _tool_output({"output": output})[1] == {"type": "input_image", "image_url": expected}
    translator = NativeToolEventTranslator()
    translator.translate(events[0])
    completed, = translator.translate(events[1])
    assert completed["params"]["item"]["contentItems"] == [
        {"type": "inputText", "text": "before\nafter"}, {"type": "inputImage", "imageUrl": expected}]
    assert parts[1] == image


@pytest.mark.parametrize("failure", ["expired", "wrong-content"])
def test_missing_kimi_preview_keeps_other_blocks_and_answer(monkeypatch, failure):
    response = BytesIO(b"not a picture")
    response.headers = Message()
    response.headers["Content-Type"] = "image/png"
    fetch = Mock(return_value=response, side_effect=TimeoutError if failure == "expired" else None)
    monkeypatch.setattr(tool_media, "urlopen", fetch)
    events = []
    items = TurnItems("s", "p", events.append, base_url="http://localhost/api/v1")
    frame = {"kind": "tool", "frameId": "1", "toolCallId": "t", "name": "ReadMediaFile",
             "state": "error", "output": [
                 {"type": "image", "source": {"kind": "session_media", "file_id": "file-2"}},
                 {"type": "text", "text": "other text"},
                 {"type": "image", "source": {"kind": "url", "url": "https://example.test/a.png"}},
                 {"type": "image", "source": {"kind": "base64", "media_type": "image/jpeg", "data": "YWJj"}}]}
    answer, _ = items.render({"state": "completed", "steps": [{"state": "completed", "frames": [
        frame, {"kind": "text", "role": "assistant", "frameId": "answer", "text": "finished"}]}]})
    assert answer == "finished"
    fetch.assert_called_once()
    completed, = NativeToolEventTranslator().translate(events[0])
    item = completed["params"]["item"]
    assert item["status"] == "failed"
    assert item["contentItems"] == [
        {"type": "inputText", "text": "[Kimi 工具图片无法读取]\nother text"},
        {"type": "inputImage", "imageUrl": "https://example.test/a.png"},
        {"type": "inputImage", "imageUrl": "data:image/jpeg;base64,YWJj"}]


@pytest.mark.parametrize("version, marked", [(None, False), ("2.2.0", True), ("2.5.3", False), ("2.5.3", True)])
def test_account_client_follows_installed_version_and_question_marker(tmp_path, version, marked):
    from management_portal.execution.providers.kimi.runtime_patch import package_directory
    from management_portal.execution.providers.kimi_code_client import KimiCodeClient, runtime_client
    from management_portal.execution.providers.session_features import MARKER

    if version:
        package = package_directory(tmp_path)
        package.mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"version": version}))
    if marked:
        (tmp_path / MARKER).touch()
    client = runtime_client(tmp_path, "http://kimi.invalid/api/v1", home=tmp_path)
    assert isinstance(client, KimiCodeClient)
    assert client.home == tmp_path
    if version == "2.5.3":
        assert isinstance(client, KimiTranscriptClient)
        assert client.native_questions is marked
    else:
        assert type(client) is KimiCodeClient


def test_transcript_replay_after_disconnect_keeps_final_text_once():
    events = []
    items = TurnItems("session", "prompt", events.append)
    frame = {"kind": "text", "frameId": "answer", "role": "assistant", "text": "答"}
    turn = {"state": "running", "steps": [{"state": "running", "frames": [frame]}]}
    assert items.render(turn)[0] == ""
    frame["text"] += "案"
    turn["state"] = turn["steps"][0]["state"] = "completed"
    turn["steps"][0]["frames"].append({"kind": "notice", "frameId": "notice"})
    assert items.render(turn)[0] == "答案"
    items.render(turn)
    assert [e["params"]["delta"] for e in events if "delta" in e["params"]] == ["答", "案"]
    assert [e["params"]["item"]["text"] for e in events if e["method"] == "item/completed"] == ["答案"]


@pytest.mark.parametrize("saved_prompt", ["p", "other"])
def test_reattach_replays_only_its_own_final_item(tmp_path, saved_prompt):
    client = KimiTranscriptClient("http://localhost", home=tmp_path)
    stream = Mock()
    client._open_event_stream = Mock(return_value=stream)
    client.transcript = Mock(return_value={"items": [{"kind": "turn", "turnId": "t", "triggerPromptId": "p",
        "state": "completed", "steps": [{"state": "completed", "frames": [
            {"kind": "text", "role": "assistant", "frameId": "answer", "text": "from transcript"}]}]}]})
    saved = {"method": "item/completed", "params": {"threadId": "s", "turnId": saved_prompt,
        "item": {"id": "s:main:answer", "type": "agentMessage", "phase": "final_answer", "text": "checkpoint"}}}
    events = []
    result = client.resume_turn(session_id="s", prompt_id="p", observed_final=saved, event_callback=events.append)
    finals = [e for e in events if e["method"] == "item/completed"]
    assert len(finals) == 1 and finals[0]["params"]["item"]["text"] == result.response
    if saved_prompt == "p":
        assert finals == [saved]
        assert all(e["method"] != "item/agentMessage/delta" for e in events)
    else:
        assert result.response == "from transcript"
    stream.close.assert_called_once()


def test_old_prompt_is_resolved_by_identity_across_transcript_pages():
    client = KimiTranscriptClient("http://localhost", home=".")
    requested = {"kind": "turn", "turnId": "old", "triggerPromptId": "p"}
    client.transcript = Mock(return_value={"items": [requested], "has_more": False})
    page = {"items": [{"kind": "turn", "turnId": "new", "triggerPromptId": "other"}], "has_more": True}
    assert client._prompt_turn("s", "p", page, True)[1] is requested
    client.transcript.assert_called_once_with("s", before="new")


def test_approvals_are_scoped_to_turn_tool_and_sent_once():
    client = KimiTranscriptClient("http://localhost", home=".")
    client._interaction = Mock()
    owner = {"state": "running", "steps": [{"frames": [{"kind": "tool", "toolCallId": "a"}]}]}
    req = {"interactionId": "id", "toolCallId": "a", "interactionKind": "approval",
           "state": "pending", "request": {"toolName": "Write"}}
    page = {"interactions": [dict(req, toolCallId="unrelated"), req]}
    resolved = set()
    for _ in range(2):
        client._resolve_interactions("s", page, owner, ["Read"], resolved)
    client._interaction.assert_called_once_with("s", "id", {"kind": "approval", "decision": "rejected", "feedback": ""})


def test_individual_subagent_stop_preserves_parent_turn():
    client = KimiTranscriptClient("http://localhost", home=".")
    client._request = Mock(side_effect=AssertionError("must not cancel the session"))
    assert client.stop_subagent(session_id="s", tool_use_id="child") == {
        "stopped": False, "reason": "unsupported_by_provider"}


def test_native_question_answer_is_bound_to_the_prompt_and_sent_once(tmp_path):
    client = KimiTranscriptClient("http://localhost", home=tmp_path)
    client._interaction = Mock()
    events = []
    question = {"id": "q", "question": "选择", "allow_other": True, "multi_select": True,
                "options": [{"id": "a", "label": "A"}]}
    req = {"interactionId": "i", "request": {"questions": [question]}}
    client._open_question("session", "prompt", req, events.append)
    key = events[0]["params"]["item"]["user_input"]["request_id"]
    reply = {"request_id": key, "answers": {"q": {"answers": ["A", "自填"]}}}
    with pytest.raises(ValueError):
        client.answer_question("session", "other", reply)
    client.answer_question("session", "prompt", reply)
    with pytest.raises(ValueError):
        client.answer_question("session", "prompt", reply)
    client._interaction.assert_called_once_with("session", "i", {"kind": "question", "method": "click",
        "answers": {"q": {"kind": "multi_with_other", "option_ids": ["a"], "other_text": "自填"}}})
    assert events[-1]["params"]["item"]["user_input"]["status"] == "answered"

def test_missing_native_session_is_distinct_from_an_unsupported_subscription():
    import pytest
    from management_portal.execution.providers.kimi_live_events import KimiSessionNotFound, UnsupportedKimiProtocol
    from management_portal.execution.providers.kimi_transcript_client import TranscriptStream

    stream = object.__new__(TranscriptStream)
    stream.session_id = "old-session"
    with pytest.raises(KimiSessionNotFound):
        stream._accept({"code": 0}, {"accepted": [], "not_found": ["old-session"]})
    with pytest.raises(UnsupportedKimiProtocol):
        stream._accept({"code": 0}, {})
    stream._accept({"code": 0}, {"accepted": ["old-session"], "not_found": []})


def test_missing_session_on_reattach_preserves_accepted_prompt(tmp_path):
    from management_portal.execution.providers.kimi_code_client import KimiCodeObservationLost
    from management_portal.execution.providers.kimi_live_events import KimiSessionNotFound

    client = KimiTranscriptClient("http://localhost", home=tmp_path)
    client._open_event_stream = Mock(side_effect=KimiSessionNotFound("gone"))
    client._request = Mock()
    with pytest.raises(KimiCodeObservationLost):
        client.run_turn(session_id="lost", prompt="original", turn_id="accepted", reattach_turn=True)
    client._request.assert_not_called()


@pytest.mark.parametrize("mode", ["seeded", "ordinary", "accepted", "injected", "race", "protocol_error"])
def test_missing_session_first_delivery_uses_original_seed_only_when_rebindable(tmp_path, mode):
    from dataclasses import replace
    from management_portal.execution.backend_contracts import BackendContext
    from management_portal.execution.providers.kimi.backend import KimiBackend
    from management_portal.execution.session.manager import SessionManager
    from management_portal.execution.providers.kimi_live_events import KimiSessionNotFound, UnsupportedKimiProtocol
    from management_portal.execution.providers.kimi_code_client import KimiCodeTurnResult
    from tests.support.dsh_backend_test_support import invocation

    turn = invocation("kimi", {})
    manager = SessionManager()
    binding = turn.request.session.binding_id
    manager.bind_session(binding, provider="kimi", backend_session_id="lost")
    session = manager.prepare(turn.request)
    store = manager.agent_data
    segment = store.put_segment(segment_type="input", content_type="text/plain", content="earlier question")
    seed = {"segments": [{"segment_id": segment}], "prompt": "current question"}
    request = replace(turn.request, metadata={} if mode == "ordinary" else {"fork_context_input": seed})
    if mode == "injected":
        session = replace(session, context_injection_count=1)
    if mode == "accepted":
        store.begin_execution(execution_id="previous", agent_id=request.agent_id,
                              actor_ref=request.actor, provider="kimi", started_at="2026-10-01T00:00:00Z")
        store.bind_execution_provider_session("previous", provider_session_ref=session.provider_session_ref)
        store.record_input_acceptance("previous", agent_id=request.agent_id, provider_turn_id="accepted")
    client = Mock(home=tmp_path)
    client.session_tools.return_value = []
    client.create_session.return_value = {"id": "replacement"}
    if mode == "race":
        def concurrent_create(**kwargs):
            manager.bind_session("concurrent-binding", provider="kimi", backend_session_id="winner")
            manager.replace_session(binding, "concurrent-binding")
            return {"id": "replacement"}
        client.create_session.side_effect = concurrent_create
    error = UnsupportedKimiProtocol if mode == "protocol_error" else KimiSessionNotFound
    client.run_turn.side_effect = [error("gone"), KimiCodeTurnResult("replacement", "turn", "done", {}, 1)]
    backend = KimiBackend(client)
    turn = backend.prepare_context_seed(replace(turn, request=request, session=session, user_prompt="current question",
                                               system_context="", attach_system_context=False,
                                               session_system_context="full rules", is_new_backend_session=False))
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    if mode == "race":
        with pytest.raises(RuntimeError, match="binding changed"):
            backend.execute(turn, context)
        client.close_session.assert_called_once_with(binding, "replacement")
        assert client.run_turn.call_count == 1
        assert manager.prepare(request).backend_session_id == "winner"
        return
    if mode != "seeded":
        with pytest.raises(error):
            backend.execute(turn, context)
        client.create_session.assert_not_called()
        assert manager.prepare(request).backend_session_id == "lost"
        return
    result = backend.execute(turn, context)
    assert result.output["message"] == "done"
    assert manager.prepare(request).backend_session_id == result.backend_session_id == "replacement"
    assert client.create_session.call_args.kwargs["system_prompt"] == "full rules"
    sent = client.run_turn.call_args_list
    assert [call.kwargs["session_id"] for call in sent] == ["lost", "replacement"]
    assert "earlier question" in sent[1].kwargs["prompt"] == sent[0].kwargs["prompt"]
    assert sent[1].kwargs["prompt"].endswith("current question")


def test_transcript_cancelled_turn_uses_portal_spelling():
    client = KimiTranscriptClient("http://localhost", home=".")
    client._request = Mock(return_value={"items": [
        {"kind": "turn", "state": "canceled"}, {"kind": "turn", "state": "interrupted"},
    ]})
    assert [item["state"] for item in client.transcript("session")["items"]] == ["cancelled", "interrupted"]
