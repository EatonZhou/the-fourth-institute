"""
:module: platform.core
"""
import hashlib
import json
from types import SimpleNamespace

import pytest

from management_portal.execution.providers.codex.overflow_compaction import _carry_items, carry_proof, matches_carry, projected_items


def test_compact_projection_keeps_order_media_and_source(tmp_path):
    text = "旧记录" * 5000
    image = {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
    tool = {"type": "function_call_output", "call_id": "a", "output": [
        {"type": "input_text", "text": text}, image,
    ]}
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "继续"}]}
    source = tmp_path / "rollout"
    before = "".join(json.dumps({"type": "response_item", "payload": i}) + "\n" for i in [tool, user])
    source.write_text(before)
    reduced, last = projected_items(source)
    assert last == user
    assert reduced["output"][1] == image
    assert hashlib.sha256(text.encode()).hexdigest() in reduced["output"][0]["text"]
    assert reduced["call_id"] == "a"
    assert source.read_text() == before


def test_compaction_keeps_provider_checkpoint_and_user_media_in_sequence():
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x" * 2048}]}
    image = {**user, "content": [{"type": "input_image", "image_url": "data:image/png;base64,AA=="}]}
    checkpoint = {"type": "compaction", "encrypted_content": "new"}
    carry = _carry_items([user, image], [user, user, image, checkpoint, image])
    assert carry[0] == user and "identical to compacted message 1" in carry[1]["content"][0]["text"]
    assert carry[2:] == [image, checkpoint, image]
    proof = carry_proof(carry)
    assert matches_carry(SimpleNamespace(replacement_history=[{"type": "additional_tools"}, *carry]), proof)
    assert not matches_carry(SimpleNamespace(replacement_history=carry[1:]), proof)
    with pytest.raises(ValueError, match="new encrypted"):
        _carry_items([checkpoint], [checkpoint])


def test_retained_instructions_can_be_interleaved_with_native_header():
    instruction = {"type": "message", "role": "developer", "content": []}
    user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "continue"}]}
    env = {**user, "content": [{"type": "input_text", "text": "<environment_context>x</environment_context>"}]}
    checkpoint = {"type": "compaction", "encrypted_content": "verified"}
    body = [user, user, checkpoint]
    proof = carry_proof([instruction, *body])
    header = [{"type": "additional_tools"}, instruction, env]
    for items, expected in [
        (header + body, True), ([env, *body], False),
        (header + [user] + body, False), (header + body[1:], False),
        (header + [user, env, user, checkpoint], False),
        (header + [user, user, {**checkpoint, "encrypted_content": "other"}], False),
    ]:
        assert matches_carry(SimpleNamespace(replacement_history=items), proof) is expected


def test_compaction_windows_keep_order_and_open_tool_exchanges():
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    user = {"type": "message", "role": "user"}
    exchange = [{"type": "function_call", "call_id": "call"}, user,
                {"type": "function_call_output", "call_id": "call"}]
    assert list(_compaction_windows([*exchange, user], target_tokens=1)) == [exchange, [user]]


def test_staged_windows_accept_complete_history_without_large_tool_outputs(tmp_path):
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    source = tmp_path / "rollout"
    messages = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": str(i) * 2000}]}
                for i in range(4)]
    source.write_text("".join(json.dumps({"type": "response_item", "payload": item}) + "\n" for item in messages))
    assert list(_compaction_windows(projected_items(source), target_tokens=1200)) == [messages[:2], messages[2:]]


def test_compaction_waiter_receives_its_failed_terminal_turn():
    from management_portal.execution.providers.codex_app_server_events import CodexEventRouter
    from management_portal.execution.providers.codex_app_server_protocol import CompactWaiter, CodexRemoteCompactOverflow

    waiter = CompactWaiter("thread")
    observe = CodexEventRouter._observe_compaction
    observe(waiter, "turn/started", {"turn": {"id": "compact"}}, None)
    for turn_id in ("earlier", "compact"):
        turn = {"id": turn_id, "status": "failed", "error": {"codexErrorInfo": "contextWindowExceeded"}}
        observe(waiter, "turn/completed", {"turn": turn}, None)
        assert waiter.event.is_set() == (turn_id == "compact")
    assert isinstance(waiter.error, CodexRemoteCompactOverflow)
    assert waiter.error.turn_id == "compact"


def test_automatic_import_compacts_prefix_only_and_archives_scratch(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from management_portal.execution.providers.codex.overflow_compaction import compact_import_prefix
    client = Mock()
    client.start_thread.return_value = {"thread": {"id": "scratch"}}
    backend = Mock()
    backend._compaction_wait_options.return_value = {}
    checkpoint = {"type": "compaction", "encrypted_content": "encrypted summary"}
    backend._latest_compaction.return_value = SimpleNamespace(replacement_history=[checkpoint])
    session = SimpleNamespace(client=client, thread_id="live", route="route", provider_cancelled=lambda: False,
                              request=SimpleNamespace(runtime_options={}, cwd="/tmp"))
    from management_portal.execution.event_projection import project_events
    from management_portal.execution.runtime_details import activity_window
    cards = []
    updates = []
    def emit(event_type, details):
        view = project_events([{"type": event_type, "details": details, "sequence": len(updates) + 1,
                                         "created_at": f"2026-12-10T01:02:0{len(updates)}Z"}])
        cards[:] = activity_window(cards, view["runtime_details"])
        assert view["outputs"] == []
        [activity] = cards
        updates.append((activity["content"], activity["status"]))
    session.context = SimpleNamespace(emit=emit)
    def user(text):
        return {"role": "user", "type": "message", "content": [{"type": "input_text", "text": text}]}
    items = [user("old history " * 5000), user("recent one"), user("recent two")]
    assert compact_import_prefix(session, backend, items) == [checkpoint]
    client.compact_thread.assert_called_once_with("scratch", cancellation_requested=session.provider_cancelled)
    assert updates == [("第 1 / 1 批", "running"), ("第 1 / 1 批", "completed")]
    inject, archive = client.request.call_args_list
    assert inject.args == ("thread/inject_items", {"threadId": "scratch", "items": items})
    assert archive.args == ("thread/archive", {"threadId": "scratch"})

    backend._latest_compaction.return_value = None
    with pytest.raises(RuntimeError, match="did not persist"):
        compact_import_prefix(session, backend, items)
    assert updates[-1] == ("第 1 / 1 批", "failed")


def test_long_imported_turn_splits_between_tool_batches():
    from management_portal.execution.providers.codex.overflow_compaction import _compaction_windows

    def exchange(call_id):
        return [{"type": "function_call", "call_id": call_id},
                {"type": "function_call_output", "call_id": call_id, "output": "ok"}]

    first, second = exchange("a"), exchange("b")
    items = [first[0], second[0], first[1], second[1]]
    last = exchange("c")
    assert list(_compaction_windows(items + last, target_tokens=1)) == [items, last]


@pytest.mark.parametrize("case", [
    "cross_model", "same_model", "unknown_model", "unknown_target", "unknown_provider",
    "tool", "checkpoint", "second", "rpc", "partial",
])
def test_rejected_import_retries_in_fresh_thread_only_before_model_work(case, monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock
    from management_portal.execution.backend_contracts import BackendContext
    from management_portal.execution.continuation_policy import successor_request
    from management_portal.execution.contracts import InputMedia
    from management_portal.execution.providers.codex.backend import CodexBackend
    from management_portal.execution.providers.codex.turn_run import CodexSession
    from management_portal.execution.providers.codex_app_server_protocol import CodexRemoteCompactOverflow
    from management_portal.execution.turn_continuation import ProviderTurnEnded
    from tests.support.codex_recovery_budget_test_support import _invocation

    invocation = _invocation()
    prefix = [{"segment_id": "cp2"}, {"segment_id": "s5"}, {"segment_id": "s6"}]
    remaining = [{"segment_id": "cp3"}, prefix[-1]]
    previous = {"reason": "import_context_overflow", "import_source": ["antigravity", "old"]}
    request = replace(invocation.request, metadata={"business_type": "resident", "fork_context_input": {"segments": prefix}},
                      input_media=(InputMedia("image", "local_path", "/tmp/image.png"),),
                      runtime_options={"model": "" if case == "unknown_target" else "target",
                                       **({"execution_continuation": previous} if case == "second" else {})})
    thread = invocation.session.backend_session_id
    invocation = replace(invocation, request=request, recovery_checkpoint={"turn_id": "failed", "backend_session_id": thread})
    if case == "rpc":
        invocation = replace(invocation, recovery_checkpoint={})
    delivery = Mock(automatic=True, remaining_references=remaining)
    delivery.source_model.return_value = (
        "" if case == "unknown_provider" else "codex",
        "target" if case == "same_model" else "" if case in {"unknown_model", "tool", "partial"} else "old",
    )
    if case == "checkpoint":
        delivery.compact_prefix.side_effect = ValueError("only the latest checkpoint")
    client = Mock()
    client.active_turn_id.return_value = ""
    items = [{"type": "userMessage"}]
    if case == "tool":
        items.append({"type": "commandExecution"})
    client.reads.iter_turns.return_value = iter([{"id": "failed", "status": "failed", "items": items,
                                                "itemsView": "summary" if case == "partial" else "full"}])
    if case == "rpc":
        from management_portal.execution.providers.codex_app_server_rpc import CodexRpcConnection
        client.run_turn.side_effect = CodexRpcConnection._response_error(
            {"message": "native overflow detail", "data": {"codexErrorInfo": "contextWindowExceeded"}}, method="turn/start")
    client.resume_turn.side_effect = CodexRemoteCompactOverflow(thread, "failed", "native overflow detail")
    backend = CodexBackend(account_registry=Mock())
    backend.observe_context_window = Mock(return_value=SimpleNamespace(tokens=1000))
    backend._resolve_client = Mock(return_value=(Mock(account_id="one"), client, thread, False))
    monkeypatch.setattr(CodexSession, "history_delivery", lambda *_a, **_k: delivery)
    monkeypatch.setattr("management_portal.execution.providers.codex.turn_run.read_codex_turn_input_recorded",
                        lambda *_a, **_k: True)
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None)
    if case in {"same_model", "unknown_target", "unknown_provider", "tool", "partial", "checkpoint"}:
        with pytest.raises(RuntimeError, match="native overflow detail") as error:
            backend.execute(invocation, context)
        if case == "checkpoint":
            assert "only the latest checkpoint" in str(error.value)
        else:
            delivery.compact_prefix.assert_not_called()
    else:
        with pytest.raises(ProviderTurnEnded) as ended:
            backend.execute(invocation, context)
        facts = ended.value.error_details
        assert facts["input_received"] == (case != "rpc")
        assert "native overflow detail" in facts["provider_reason"]
        retry = successor_request(request, facts)
        if case == "unknown_model":
            assert retry.runtime_options["execution_continuation"]["import_source"] == ["codex", ""]
        assert retry.metadata["codex_history_reset"] == {"session_id": thread, "route": "one"}
        assert retry.metadata["fork_context_input"]["segments"] == remaining
        assert retry.prompt == request.prompt and retry.input_media == request.input_media
        from management_portal.execution.session.manager import SessionManager
        sessions = SessionManager(agent_data=Mock())
        sessions.agent_data.provider_binding.return_value = {"backend_session_id": thread, "provider": "codex",
                                                            "backend_route_id": "one"}
        prepared = sessions.prepare(retry)
        assert prepared.is_new_backend_session and not prepared.backend_session_id
        assert delivery.compact_prefix.call_args.kwargs == {"attempt_id": request.execution_id if case == "rpc" else "failed"}
        if case == "second":
            delivery.source_model.assert_not_called()
    assert client.run_turn.call_count == int(case == "rpc")
    client.compact_thread.assert_not_called()


def test_historical_replace_projects_only_shared_prefix_and_suffix():
    from management_portal.execution.providers.codex.overflow_compaction import project_append_edits
    prefix, suffix = "a" * 5000, "z" * 6000
    args = {"old_string": prefix + "removed" + suffix, "new_string": prefix + "inserted" + suffix}
    call = {"type": "function_call", "name": "edit", "arguments": json.dumps(args)}
    assert project_append_edits([call]) == [call]  # Earlier import receipts use the append-only projection.
    reduced, = project_append_edits([call], include_replacements=True)
    pair = json.loads(reduced["arguments"])
    assert len(reduced["arguments"]) < 2000
    assert "removed" in pair["old_string"]
    assert pair["old_string"].replace("removed", "inserted") == pair["new_string"]

def test_import_batches_accumulate_before_returning_checkpoint():
    from unittest.mock import Mock
    from management_portal.execution.providers.codex.overflow_compaction import compact_import_prefix

    client, backend, session = Mock(), Mock(), Mock()
    session.client = client
    client.start_thread.return_value = {"thread": {"id": "scratch"}}
    backend._compaction_wait_options.return_value = {}
    checkpoint = {"type": "compaction", "encrypted_content": "final"}
    backend._latest_compaction.return_value = SimpleNamespace(replacement_history=[checkpoint])
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": str(i)*2000}]}
             for i in range(4)]
    assert compact_import_prefix(session, backend, items, target_tokens=750) == [checkpoint]
    assert client.compact_thread.call_count == 4
    assert [c.args[1]["items"] for c in client.request.call_args_list[:-1]] == [[i] for i in items]
    assert [c.args[1]["batch"] for c in session.context.emit.call_args_list] == [1, 2, 3, 4, 4]
    assert session.context.emit.call_args.args[1] == {"batch": 4, "total": 4, "status": "completed"}
    client.compact_thread.side_effect = [None, RuntimeError("interrupted")]
    with pytest.raises(RuntimeError, match="interrupted"):
        compact_import_prefix(session, backend, items, target_tokens=750)
    assert client.request.call_args.args == ("thread/archive", {"threadId": "scratch"})
    backend._latest_compaction.assert_called_once()
