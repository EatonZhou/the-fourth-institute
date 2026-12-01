"""Interrupted native turns must not replace an undelivered request with continue.

:module: execution.harness
:importance: P1
:design: decision_3e8c2a7f91d4
"""
import json
from dataclasses import replace
from unittest import mock

import pytest

from management_portal.execution.providers.codex_app_server_protocol import CodexTurnInterrupted, CodexTurnResult
from management_portal.execution.backend_contracts import BackendContext
from management_portal.execution.providers.codex.backend import CodexBackend
from management_portal.execution.contracts import ExecutionRecoveryDeferred, InputMedia
from management_portal.execution.providers.codex.rollout_history import read_codex_turn_input_recorded
from tests.support.codex_recovery_budget_test_support import _invocation


def _event(kind, turn="original"):
    return {"type": "event_msg", "payload": {"type": kind, "turn_id": turn}}


def _input(text):
    return {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": text}]}}


def _write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_delivery_evidence_requires_exact_terminal_turn(tmp_path, subtests):
    """Codex 恢复按完整原生轮次核验输入是否已记录"""
    start, end = _event("task_started"), _event("turn_aborted")
    for name, rows, expected in [
        ("before_input", [start, end], False),
        ("after_input", [start, _input("original task"), end], True),
        ("other_context", [start, _input("environment context"), end], None),
        ("tool_without_input", [start, {"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "already-executed"}}, end], None),
        ("active", [start, _input("original task")], None),
        ("missing_start", [_input("original task"), end], None),
        ("adjacent", [start, end, _event("task_started", "next"), _input("original task"), _event("task_complete", "next")], False),
        ("compaction", [start, {"type": "compacted", "payload": {"replacement_history": [_input("original task")]}}, end], False),
        ("rollback", [start, end, _event("thread_rolled_back")], None),
    ]:
        with subtests.test(name=name):
            path = tmp_path / "native.jsonl"
            _write(path, rows)
            assert read_codex_turn_input_recorded(path, "original", expected_prompt="original task") is expected
    assert read_codex_turn_input_recorded(tmp_path / "missing", "original") is None
    path.write_text(json.dumps(start) + "\n" + json.dumps(end))
    assert read_codex_turn_input_recorded(path, "original") is None


def test_recovery_resends_unrecorded_input_with_attachments_and_persists_choice(tmp_path, subtests):
    """Codex 未记录输入的中断重发原请求和附件"""
    for recorded in [False, True, None]:
        for durable in [False, True]:
            with subtests.test(recorded=recorded, durable=durable):
                invocation = _invocation()
                request = replace(invocation.request, input_media=(InputMedia("image", "local_path", "/tmp/original.png"),))
                state = {"original_turn_id": "original", "phase": "ready_to_continue", "continuation_prompt": "continue"} if durable else {}
                invocation = replace(invocation, request=request, recovery_checkpoint={"turn_id": "original", "provider_recovery_state": state})
                path = tmp_path / "native.jsonl"
                rows = [_event("task_started")]
                if recorded:
                    rows.append(_input(invocation.user_prompt))
                if recorded is not None:
                    rows.append(_event("turn_aborted"))
                _write(path, rows)
                registry, client = mock.Mock(), mock.Mock()
                registry.find_thread_rollout.return_value = path
                thread = invocation.session.backend_session_id
                client.resume_turn.side_effect = CodexTurnInterrupted(thread, "original", "interrupted")
                client.run_turn.return_value = CodexTurnResult(thread_id=thread, turn_id="recovered", response="done",
                                                             turn={"id": "recovered", "status": "completed"}, token_usage={})
                backend = CodexBackend(account_registry=registry)
                backend._resolve_client = mock.Mock(return_value=(mock.Mock(account_id="one"), client, thread, False))
                saved, events = [], []
                context = BackendContext(emit_event=lambda k, v: events.append((k, v)), cancellation_requested=lambda: False,
                                         set_interrupt_target=lambda *_a: None, set_provider_recovery_state=lambda s: saved.append(dict(s)))
                with mock.patch('management_portal.execution.providers.continuation.wait_before_continuation', return_value=True):
                    if recorded is None:
                        with pytest.raises(ExecutionRecoveryDeferred, match="input delivery"):
                            backend.execute(invocation, context)
                        client.run_turn.assert_not_called()
                        continue
                    assert backend.execute(invocation, context).output["message"] == "done"
                assert client.run_turn.call_args.args[1] == ("continue" if recorded else invocation.user_prompt)
                assert client.run_turn.call_args.kwargs["images"] == ([] if recorded else ["/tmp/original.png"])
                assert saved[-1]["original_input_recorded"] is recorded
                sent = [v for k, v in events if k == "recovery_input_sent"]
                assert sent[-1]["input_delivery"] == ("continued" if recorded else "resent")


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("result", ["committed", "uncommitted", "reclaimed", "unreadable", "second_overflow",
                                    "late_terminal", "reclaimed_preparation", "direct_overflow", "typed_overflow", "api_overflow"])
def test_remote_compact_overflow_requires_new_native_history(tmp_path, recorded, result):
    """远端压缩溢出只在原线程提交了新历史后按投递凭证续办"""
    from management_portal.execution.providers.codex_app_server_protocol import CodexRemoteCompactOverflow, CodexTurnContinuationRequired, terminal_turn_error

    invocation = _invocation()
    thread = invocation.session.backend_session_id
    reason = ("Error running remote compact task: Codex ran out of room in the model's context window. "
              "Start a new thread or clear earlier history before retrying.")
    turn = {"id": "original", "status": "failed", "error": {"message": reason}}
    if result == "direct_overflow":
        reason = reason.removeprefix("Error running remote compact task: ")
        turn["error"]["message"] = reason
    elif result == "typed_overflow":
        reason = "Context limit reached"
        turn["error"] = {"message": reason, "codexErrorInfo": "contextWindowExceeded"}
    elif result == "api_overflow":
        reason = "Input exceeds the available tokens"
        turn["error"] = {"message": reason, "code": "context_length_exceeded"}
    failure = terminal_turn_error(thread, turn)
    assert isinstance(failure, CodexRemoteCompactOverflow)
    assert str(failure) == "Codex turn failed: " + reason
    path = tmp_path / "native.jsonl"
    rows = [_event("task_started")]
    if recorded:
        rows.append(_input(invocation.user_prompt))
    if result not in {"unreadable", "late_terminal"}:
        rows.append(_event("task_complete"))
        if result == "api_overflow":
            rows[-1]["payload"]["error"] = turn["error"]
    client, registry = mock.Mock(), mock.Mock()
    registry.find_thread_rollout.return_value = path
    backend = CodexBackend(account_registry=registry)
    backend._resolve_client = mock.Mock(return_value=(mock.Mock(account_id="one"), client, thread, False))
    backend.observe_context_window = mock.Mock(return_value=mock.Mock(tokens=100000))
    saved = []
    context = BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                             set_interrupt_target=lambda *_: None,
                             set_provider_recovery_state=lambda state: saved.append(dict(state)))
    client.active_turn_id.return_value = ""
    client.resume_turn.side_effect = failure
    client.run_turn.return_value = CodexTurnResult(thread, "next", "done", {}, {})
    if result == "second_overflow":
        client.run_turn.side_effect = terminal_turn_error(thread, {**turn, "id": "next"})
    compact = {"type": "compacted", "payload": {"replacement_history": [
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "summary"}]},
    ]}}
    _write(path, [compact, *rows])
    baseline = backend._latest_compaction(mock.Mock(account_id="one"), thread).fingerprint

    def commit(*_args, **_kwargs):
        with path.open("a") as stream:
            stream.write(json.dumps({**compact, "timestamp": "2026-11-28T12:00:00Z"}) + "\n")

    checkpoint = {}
    if result == "reclaimed_preparation":
        checkpoint = {"kind": "terminal_turn", "turn_id": "original", "turn": turn,
                      "overflow_attempt": {"turn_id": "original", "baseline": baseline, "preparing_staged": True}}
    elif result == "reclaimed":
        commit()
        checkpoint = {"kind": "terminal_turn", "turn_id": "original", "turn": turn,
                      "overflow_attempt": {"turn_id": "original", "baseline": baseline}}
    elif result != "uncommitted":
        client.compact_thread.side_effect = commit
    if result == "late_terminal":
        def thread_error_before_flush(_thread, _prompt, **options):
            options["turn_started_callback"]("original")
            raise CodexTurnContinuationRequired(thread, "original", "provider_system_error")

        client.run_turn.side_effect = thread_error_before_flush
        with pytest.raises(ExecutionRecoveryDeferred, match="terminal result"):
            backend.execute(invocation, context)
        client.run_turn.assert_called_once()
        client.compact_thread.assert_not_called()
        checkpoint = saved[-1]
        assert checkpoint["turn_id"] == "original"
        terminal = _event("task_complete")
        terminal["payload"]["error"] = {"message": "Context limit reached", "codex_error_info": "context_window_exceeded"}
        _write(path, [compact, *rows, terminal])
        client.run_turn.side_effect = None
    invocation = replace(invocation, recovery_checkpoint={"turn_id": "original", "provider_recovery_state": checkpoint})
    if result in {"uncommitted", "unreadable"}:
        expected = ExecutionRecoveryDeferred if result == "unreadable" else RuntimeError
        with pytest.raises(expected, match="input delivery|without a committed replacement"):
            backend.execute(invocation, context)
        client.run_turn.assert_not_called()
    elif result == "second_overflow":
        with pytest.raises(CodexRemoteCompactOverflow):
            backend.execute(invocation, context)
        client.run_turn.assert_called_once()
    else:
        if result == "reclaimed_preparation":
            with mock.patch('management_portal.execution.providers.codex.overflow_compaction.staged_compaction',
                            side_effect=commit) as stage:
                assert backend.execute(invocation, context).output["message"] == "done"
            stage.assert_called_once()
        else:
            assert backend.execute(invocation, context).output["message"] == "done"
        target, prompt = client.run_turn.call_args.args
        assert target == thread
        if recorded:
            assert prompt.startswith("Continue the current task from the compacted history.")
            assert invocation.user_prompt not in prompt
        else:
            assert prompt == invocation.user_prompt
        assert "model_context_window" not in client.run_turn.call_args.kwargs["config"]
        if result == "late_terminal":
            client.resume_turn.assert_not_called()
            assert client.run_turn.call_count == 2
    if result in {"reclaimed", "reclaimed_preparation", "unreadable"}:
        client.compact_thread.assert_not_called()
        assert client.unload_for_compaction_config.call_count == int(result != "unreadable")
    else:
        assert client.unload_for_compaction_config.call_count == (1 if result == "uncommitted" else 2)
        client.compact_thread.assert_called_once()
        assert client.compact_thread.call_args.args == (thread,)
        assert client.compact_thread.call_args.kwargs["config"]["model_context_window"] == 50000
        assert any(s.get("overflow_attempt") == {"turn_id": "original", "baseline": baseline} for s in saved)
