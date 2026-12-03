"""Codex turns that end without a final answer or are interrupted: continuation policy and limits,
interrupt and Goal pause.

:module: execution.service
:importance: P2
"""
from __future__ import annotations

import threading
from unittest import mock

from management_portal.execution.turn_continuation import ProviderTurnEnded
import pytest

pytestmark = pytest.mark.usefixtures("registered_execution_defaults")

from management_portal.execution.providers.codex_app_server_protocol import CodexCompactionInProgress, CodexThreadWriterBusy, CodexTurnContinuationRequired, CodexTurnInterrupted, CodexTurnRetryableFailure
from management_portal.execution import backend_contracts; from management_portal.execution.providers.codex import backend as codex_backend, turn_run as codex_turn_run
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.contracts import (
    ExecutionRecoveryDeferred,
    ExecutionRequest,
    SessionOptions,
)
from management_portal.execution.harness.core import ProviderErrorRecoveryPolicy
from management_portal.execution.session.manager import RuntimeSession


@pytest.fixture
def recorded_codex_input(monkeypatch):
    """Recovery-policy cases start after Codex has recorded the original input.

    Delivery absence/uncertainty and resend behavior are exercised separately
    against real rollout fixtures in test_codex_input_recovery.py.
    """
    monkeypatch.setattr(
        codex_turn_run, "read_codex_turn_input_recorded", lambda *_args, **_kwargs: True,
    )


@pytest.mark.usefixtures("recorded_codex_input")
@pytest.mark.parametrize("failure", [
    CodexTurnContinuationRequired("thread", "accepted", "missing_final_response"),
    CodexTurnInterrupted("thread", "accepted", "provider interrupted"),
    CodexTurnRetryableFailure("thread", "accepted", "provider overloaded", "capacity"),
])
def test_codex_terminal_fact_ends_the_adapter_call(failure):
    from tests.support.codex_recovery_budget_test_support import _invocation
    client = mock.Mock()
    client.run_turn.side_effect = failure
    with pytest.raises(ProviderTurnEnded) as ended:
        codex_backend.CodexBackend(client_factory=lambda _socket: client).execute(
            _invocation(), backend_contracts.BackendContext(emit_event=lambda *_: None,
                cancellation_requested=lambda: False, set_interrupt_target=lambda *_: None))
    assert ended.value.error_details["input_received"] is True
    assert ended.value.error_details["reason"] in {"provider_system_error", "missing_final_response"}
    client.run_turn.assert_called_once()
    client.resume_turn.assert_not_called()


@pytest.mark.parametrize("goal", [False, True])
def test_new_execution_adopts_successor_without_submitting_input(goal):
    from dataclasses import replace
    from tests.support.codex_recovery_budget_test_support import _invocation
    from management_portal.execution.providers.codex_app_server_protocol import CodexGoalResult, CodexTurnResult

    invocation = _invocation()
    thread = invocation.session.backend_session_id
    options = {"execution_continuation": {"successor_turn_id": "successor"}}
    client = mock.Mock()
    if goal:
        options["goal"] = {"action": "set", "objective": "finish"}
        client.run_goal.return_value = CodexGoalResult(thread, "successor", "done", {"status": "complete"}, {})
    else:
        client.resume_turn.return_value = CodexTurnResult(thread, "successor", "done", {}, {})
    request = replace(invocation.request, runtime_options=options)
    result = codex_backend.CodexBackend(client_factory=lambda _socket: client).execute(
        replace(invocation, request=request),
        backend_contracts.BackendContext(emit_event=lambda *_: None, cancellation_requested=lambda: False,
                                        set_interrupt_target=lambda *_: None))
    assert result.output["turn_id"] == "successor"
    client.run_turn.assert_not_called()
    if goal:
        assert client.run_goal.call_args.kwargs["action"] == "observe"
        assert client.run_goal.call_args.kwargs["turn_id"] == "successor"
    else:
        assert client.resume_turn.call_args.args == (thread, "successor")


def test_adopted_goal_replays_a_turn_that_finished_before_its_worker_started(tmp_path):
    from dataclasses import replace
    from tests.support.codex_recovery_budget_test_support import _invocation
    from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient

    invocation = _invocation()
    thread = invocation.session.backend_session_id
    turn_id = "019f0000-0000-7000-8000-000000000222"
    client = CodexAppServerClient(tmp_path / "unused")
    client.goals._load_thread = mock.Mock()
    client.rpc.request = mock.Mock(return_value={"goal": {"status": "complete"}})
    snapshot = {"id": turn_id, "status": "completed", "items": [
        {"id": "final", "type": "agentMessage", "phase": "final_answer", "text": "from snapshot"}]}
    client.reads.read_turn = mock.Mock(return_value=snapshot)
    client.reads.iter_turns = mock.Mock(return_value=[snapshot])
    client.reads.read_active_turn = mock.Mock(return_value=None)
    options = {"goal": {"action": "set", "objective": "finish"},
               "execution_continuation": {"successor_turn_id": turn_id}}
    backend = codex_backend.CodexBackend()
    backend._resolve_client = mock.Mock(return_value=(mock.Mock(account_id="one"), client, thread, False))
    backend._canonical_replay_turn = lambda _account, _thread, turn: turn
    try:
        result = backend.execute(replace(invocation, request=replace(invocation.request, runtime_options=options)),
                                 backend_contracts.BackendContext(emit_event=lambda *_: None,
                                 cancellation_requested=lambda: False, set_interrupt_target=lambda *_: None))
    finally:
        client.close()
    assert result.output["message"] == "from snapshot"
    assert result.output["turn_id"] == turn_id
    assert [call.args[0] for call in client.rpc.request.call_args_list] == ["thread/goal/get"]


def test_codex_interrupt_reaches_turn_before_blocking_goal_pause() -> None:
    """codex 中断先送达轮次，不被阻塞的 Goal 暂停请求拖延"""
    from concurrent.futures import ThreadPoolExecutor

    interrupted = threading.Event()
    pausing = threading.Event()
    release = threading.Event()
    client = mock.Mock()
    client.interrupt_turn.side_effect = lambda *_: interrupted.set() or {}

    def pause(method, params, **kwargs):
        assert method == "thread/goal/set"
        assert params == {"threadId": "thread-stop", "status": "paused"}
        pausing.set()
        release.wait(5)
        return {}

    client.request.side_effect = pause
    backend = mock.Mock()
    backend.client_factory.return_value = client
    with ThreadPoolExecutor(max_workers=1) as executor:
        stopped = executor.submit(
            codex_backend.CodexBackend.interrupt, backend,
            backend_session_id="thread-stop", turn_id="turn-stop",
            backend_route_id="route-stop", runtime_options={"goal": {"objective": "finish"}},
        )
        try:
            assert pausing.wait(1)
            assert interrupted.is_set(), "Goal pause must not delay turn/interrupt"
        finally:
            release.set()
        assert stopped.result(timeout=1) is True
    client.interrupt_turn.assert_called_once_with("thread-stop", "turn-stop")


def test_codex_interrupt_preserves_goal_pause_semantics(subtests, isolated_portal_case):
    """codex 中断在有轮次时中断轮次、有 Goal 时暂停 Goal，两者都未成功时返回失败"""
    for turn_id, goal, pause_fails, expected in [
    ("turn-stop", None, False, True),
    ("turn-stop", {}, True, True),
    ("", {}, False, True),
    ("", {}, True, False),
    ("", None, False, False),
]:
        with subtests.test(turn_id=turn_id, goal=goal, pause_fails=pause_fails, expected=expected), isolated_portal_case() as case_path:
            client = mock.Mock()
            if pause_fails:
                client.request.side_effect = TimeoutError("Goal API unavailable")
            backend = mock.Mock()
            backend.client_factory.return_value = client
            result = codex_backend.CodexBackend.interrupt(
                backend, backend_session_id="thread-stop", turn_id=turn_id,
                backend_route_id="route-stop", runtime_options={"goal": goal},
            )
            assert result is expected
            assert client.interrupt_turn.call_count == bool(turn_id)
            assert client.request.call_count == isinstance(goal, dict)


@pytest.mark.usefixtures("recorded_codex_input")
def test_codex_interrupt_attempts_goal_pause_even_if_turn_request_fails_contracts(subtests, isolated_portal_case):
    """codex 轮次中断失败仍尝试暂停 Goal，线程被占用或正在压缩时延后重试

    :module: resident.fork-handoff
    :importance: P1
    """
    with subtests.test(contract='test_codex_interrupt_attempts_goal_pause_even_if_turn_request_fails'), isolated_portal_case() as case_path:
        client = mock.Mock()
        client.interrupt_turn.side_effect = RuntimeError("turn interrupt failed")
        backend = mock.Mock()
        backend.client_factory.return_value = client
        with pytest.raises(RuntimeError, match="turn interrupt failed"):
            codex_backend.CodexBackend.interrupt(
                backend, backend_session_id="thread-stop", turn_id="turn-stop",
                backend_route_id="route-stop", runtime_options={"goal": {}},
            )
        client.request.assert_called_once_with(
            "thread/goal/set", {"threadId": "thread-stop", "status": "paused"}, timeout=30.0,
        )
    with subtests.test(contract='test_codex_backend_does_not_continue_interruption_without_harness_policy'), isolated_portal_case() as case_path:
        client = mock.Mock()
        thread_id = "019f0000-0000-7000-8000-000000000488"
        client.run_turn.side_effect = CodexTurnInterrupted(
            thread_id,
            "turn-interrupted",
        )
        request = ExecutionRequest.new(
            actor="sample_admin",
            prompt="work",
            service_type="agent_session",
            provider="codex",
            operation="turn",
            cwd="/tmp",
            session=SessionOptions(
                mode="persistent",
                binding_id="provider:no-interruption-recovery",
                backend_route_id="one",
            ),
        )

        with pytest.raises(CodexTurnInterrupted):
            codex_backend.CodexBackend(
                client_factory=lambda _socket_path: client,
            ).execute(
                BackendInvocation(
                    request=request,
                    session=RuntimeSession(
                        mode="persistent",
                        binding_id=request.session.binding_id,
                        backend_session_id=thread_id,
                        backend_route_id="one",
                        is_new_backend_session=False,
                    ),
                    user_prompt=request.prompt,
                    system_context="",
                    attach_system_context=False,
                    is_new_backend_session=False,
                ),
                backend_contracts.BackendContext(
                    emit_event=lambda *_args: None,
                    cancellation_requested=lambda: False,
                    set_interrupt_target=lambda *_args: None,
                ),
            )

        assert client.run_turn.call_count == 1
    with subtests.test(contract='test_codex_backend_defers_thread_owned_by_another_process'), isolated_portal_case() as case_path:
        client = mock.Mock()
        thread_id = "019f0000-0000-7000-8000-000000000486"
        client.run_turn.side_effect = CodexThreadWriterBusy(
            f"thread {thread_id} already has an active writer"
        )
        request = ExecutionRequest.new(
            actor="sample_admin",
            prompt="continue when the terminal releases the session",
            service_type="agent_session",
            provider="codex",
            operation="turn",
            cwd="/tmp",
            session=SessionOptions(
                mode="persistent",
                binding_id="resident:writer-busy",
                backend_route_id="zero",
            ),
        )
        recovery_states: list[dict] = []

        with pytest.raises(ExecutionRecoveryDeferred) as raised:
            codex_backend.CodexBackend(
                client_factory=lambda _socket_path: client,
            ).execute(
                BackendInvocation(
                    request=request,
                    session=RuntimeSession(
                        mode="persistent",
                        binding_id=request.session.binding_id,
                        backend_session_id=thread_id,
                        backend_route_id="zero",
                        is_new_backend_session=False,
                    ),
                    user_prompt=request.prompt,
                    system_context="",
                    attach_system_context=False,
                    is_new_backend_session=False,
                ),
                backend_contracts.BackendContext(
                    emit_event=lambda *_args: None,
                    cancellation_requested=lambda: False,
                    set_interrupt_target=lambda *_args: None,
                    set_provider_recovery_state=recovery_states.append,
                ),
            )

        assert raised.value.retry_after_seconds == 30
        assert recovery_states[-1] == {
            "kind": "thread_writer_busy",
            "thread_id": thread_id,

            "original_input_recorded": False,
            "recovery_budget": {"attempts": 1, "turn_id": "", "completed_item_ids": []},
        }
    with subtests.test(contract='test_codex_backend_defers_provider_compaction_without_failing_task'), isolated_portal_case() as case_path:
        client = mock.Mock()
        thread_id = "019f0000-0000-7000-8000-000000000487"
        client.run_turn.side_effect = CodexCompactionInProgress(
            "Codex context compaction is still active"
        )
        request = ExecutionRequest.new(
            actor="sample_admin",
            prompt="continue after provider compaction",
            service_type="agent_session",
            provider="codex",
            operation="turn",
            cwd="/tmp",
            session=SessionOptions(
                mode="persistent",
                binding_id="resident:compaction-in-progress",
                backend_route_id="zero",
            ),
        )
        recovery_states: list[dict] = []

        with pytest.raises(ExecutionRecoveryDeferred) as raised:
            codex_backend.CodexBackend(
                client_factory=lambda _socket_path: client,
            ).execute(
                BackendInvocation(
                    request=request,
                    session=RuntimeSession(
                        mode="persistent",
                        binding_id=request.session.binding_id,
                        backend_session_id=thread_id,
                        backend_route_id="zero",
                        is_new_backend_session=False,
                    ),
                    user_prompt=request.prompt,
                    system_context="",
                    attach_system_context=False,
                    is_new_backend_session=False,
                ),
                backend_contracts.BackendContext(
                    emit_event=lambda *_args: None,
                    cancellation_requested=lambda: False,
                    set_interrupt_target=lambda *_args: None,
                    set_provider_recovery_state=recovery_states.append,
                ),
            )

        assert raised.value.retry_after_seconds == 5
        assert recovery_states[-1] == {
            "kind": "thread_writer_busy",
            "thread_id": thread_id,

            "original_input_recorded": False,
            "recovery_budget": {"attempts": 0, "turn_id": "", "completed_item_ids": []},
        }


def test_codex_backend_does_not_continue_cancelled_interruption() -> None:
    """用户取消导致的 codex 中断不自动续接，以取消结束"""
    client = mock.Mock()
    thread_id = "019f0000-0000-7000-8000-00000000048b"
    cancelled = False

    def interrupt_turn(*_args, **_kwargs):
        nonlocal cancelled
        cancelled = True
        raise CodexTurnInterrupted(thread_id, "turn-cancelled", "cancelled")

    client.run_turn.side_effect = interrupt_turn
    request = ExecutionRequest.new(
        actor="sample_admin",
        prompt="work",
        service_type="agent_session",
        provider="codex",
        operation="turn",
        cwd="/tmp",
        session=SessionOptions(
            mode="persistent",
            binding_id="provider:cancelled-interruption",
            backend_route_id="one",
        ),
    )

    with pytest.raises(InterruptedError, match="cancelled"):
        codex_backend.CodexBackend(
            client_factory=lambda _socket_path: client,
        ).execute(
            BackendInvocation(
                request=request,
                session=RuntimeSession(
                    mode="persistent",
                    binding_id=request.session.binding_id,
                    backend_session_id=thread_id,
                    backend_route_id="one",
                    is_new_backend_session=False,
                ),
                user_prompt=request.prompt,
                system_context="",
                attach_system_context=False,
                is_new_backend_session=False,
                provider_error_recovery=ProviderErrorRecoveryPolicy(),
            ),
            backend_contracts.BackendContext(
                emit_event=lambda *_args: None,
                cancellation_requested=lambda: cancelled,
                set_interrupt_target=lambda *_args: None,
            ),
        )

    assert client.run_turn.call_count == 1


def test_codex_backend_does_not_require_new_compaction_for_replayed_item() -> None:
    """恢复时回放的历史压缩事件不要求生成新的压缩记录"""
    client = mock.Mock()
    thread_id = "019f0000-0000-7000-8000-000000000488"

    def resume_turn(*_args: object, **kwargs: object) -> object:
        callback = kwargs["event_callback"]
        assert callable(callback)
        callback({
            "method": "item/completed",
            "params": {
                "threadId": thread_id,
                "turnId": "historical-compaction-turn",
                "item": {"type": "contextCompaction"},
            },
        })
        return mock.Mock(
            thread_id=thread_id,
            turn_id="recovered-successor-turn",
            response="recovered result",
            token_usage={},
        )

    client.resume_turn.side_effect = resume_turn
    request = ExecutionRequest.new(
        actor="sample_admin",
        prompt="continue",
        service_type="agent_session",
        provider="codex",
        operation="turn",
        cwd="/tmp",
        session=SessionOptions(
            mode="persistent",
            binding_id="resident:replayed-compaction",
            backend_route_id="zero",
        ),
    )
    backend = codex_backend.CodexBackend(
        client_factory=lambda _socket_path: client,
    )
    existing = mock.Mock(fingerprint="already-committed-compaction")
    backend._latest_compaction = mock.Mock(return_value=existing)

    def record_new_compaction(**kwargs: object) -> None:
        if kwargs["required"]:
            raise RuntimeError(
                "Codex compact completed without a committed replacement context"
            )

    backend._record_new_compaction = mock.Mock(
        side_effect=record_new_compaction,
    )

    result = backend.execute(
        BackendInvocation(
            request=request,
            session=RuntimeSession(
                mode="persistent",
                binding_id=request.session.binding_id,
                backend_session_id=thread_id,
                backend_route_id="zero",
                is_new_backend_session=False,
            ),
            user_prompt=request.prompt,
            system_context="",
            attach_system_context=False,
            is_new_backend_session=False,
            recovery_checkpoint={"turn_id": "historical-compaction-turn"},
        ),
        backend_contracts.BackendContext(
            emit_event=lambda *_args: None,
            cancellation_requested=lambda: False,
            set_interrupt_target=lambda *_args: None,
        ),
    )

    assert result.output["message"] == "recovered result"
    assert backend._record_new_compaction.call_args.kwargs["required"] is False


@pytest.mark.parametrize("handover", [False, True])
def test_cancelled_approval_ends_original_execution_without_successor(handover):
    from dataclasses import replace
    from tests.support.codex_recovery_budget_test_support import _invocation

    invocation = _invocation()
    turn_id = "original"
    thread = invocation.session.backend_session_id
    client = mock.Mock()
    if handover:
        invocation = replace(invocation, recovery_checkpoint={
            "turn_id": turn_id, "provider_recovery_state": {
                "cancelled_approval_turn": turn_id, "turn_id": turn_id, "kind": "terminal_turn",
                "turn": {"id": turn_id, "status": "interrupted"},
            },
        })
    else:
        def run(*args, **kwargs):
            kwargs["turn_started_callback"](turn_id)
            kwargs["event_callback"]({"method": "item/completed", "params": {
                "threadId": thread, "turnId": turn_id, "item": {"type": "userInputResponse",
                    "user_input": {"status": "cancelled", "response": {"decision": "cancel"}}},
            }})
            raise CodexTurnContinuationRequired(thread, turn_id, "provider_system_error")
        client.run_turn.side_effect = run
    with pytest.raises(InterruptedError):
        codex_backend.CodexBackend(client_factory=lambda _socket: client).execute(
            invocation, backend_contracts.BackendContext(emit_event=lambda *_: None,
                cancellation_requested=lambda: False, set_interrupt_target=lambda *_: None))
    assert client.run_turn.call_count == int(not handover)
    client.resume_turn.assert_not_called()
