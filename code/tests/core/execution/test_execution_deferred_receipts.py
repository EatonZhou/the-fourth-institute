"""Recovery after a Provider accepts work but the first receipt fails.

:module: execution.service
"""
import pytest

from management_portal.execution import durable_tasks
from management_portal.execution.contracts import ExecutionInputControl, ExecutionRequest, ExecutionResult, SessionOptions
from management_portal.execution.session.manager import SessionManager
from management_portal.features.registry import contributions
from management_common.tasks import store as business_tasks_store
from tests.support.execution_token_usage_test_support import WORKER_ID, _scheduler


@pytest.mark.parametrize("ack_first", [False, True])
def test_failed_turn_recovers_provider_receipts_and_session_from_the_committed_checkpoint(ack_first):
    business_tasks_store.install()
    scheduler = _scheduler()
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="start", provider="codex", service_type="agent_session", operation="turn",
        agent_id="resident_333333333333", session=SessionOptions(mode="persistent", binding_id="test:recover", backend_route_id="one"),
    )
    scheduler.submit(request)
    claim = scheduler.claim(worker_id=WORKER_ID, capabilities=["agent_session:codex"])
    owner = {"worker_id": WORKER_ID, "claim_token": claim["claim_token"]}
    execution_id = request.execution_id
    scheduler.start(execution_id, **owner)
    checkpoint = {"provider": "codex", "turn_id": "turn-1", "backend_session_id": "session-1",
                  "backend_route_id": "one"}
    scheduler.checkpoint(execution_id, checkpoint=checkpoint, **owner)
    controls = [ExecutionInputControl.new(execution_id=execution_id, actor=request.actor,
                input=[{"type": "text", "text": value}]) for value in ("delivered", "pending")]
    for control in controls:
        scheduler.submit_input_control(control)
    scheduler.checkpoint(execution_id, checkpoint={**checkpoint, "accepted_control_ids": [controls[0].control_id],
                         "pending_session_binding": {"context_injection_count": 1}}, **owner)
    scheduler.finish(ExecutionResult(execution_id, status="failed", error="failed turn"), **owner)
    assert [scheduler.input_control(control.control_id)["status"] for control in controls] == ["delivered", "failed"]
    assert dict(contributions("business_tasks.handlers.ExecutionService"))["execution"] is durable_tasks.register_handlers
    with business_tasks_store.database().read() as connection:
        row = connection.execute("SELECT payload FROM tasks WHERE kind=%s AND task_id=%s",
                                 (durable_tasks.BIND, execution_id)).fetchone()
    successor = ExecutionRequest.new(actor=request.actor, agent_id=request.agent_id, prompt="continue",
                                     provider="codex", service_type="agent_session", operation="turn",
                                     session=request.session)
    scheduler.submit(successor)
    assert not scheduler.claim(worker_id=WORKER_ID, capabilities=["agent_session:codex"])["claimed"]
    # The caller can acknowledge a failed result before the deferred binding
    # has been committed. The next turn must still wait for that binding.
    if ack_first:
        scheduler.acknowledge(execution_id, actor=request.actor)
        acknowledged = scheduler.acknowledge(execution_id, actor=request.actor)
        assert acknowledged["request"] == {}
        assert not scheduler.claim(worker_id=WORKER_ID, capabilities=["agent_session:codex"])["claimed"]
        assert scheduler.snapshot(successor.execution_id)["scheduler"]["queue_reason"] == "session_binding"
        with scheduler.changes.connect() as connection:
            saved = connection.execute(
                "SELECT request_json, checkpoint_json FROM executions WHERE execution_id=%s", (execution_id,),
            ).fetchone()
        assert saved["request_json"] == {"session": {"binding_id": request.session.binding_id}}
        assert saved["checkpoint_json"] == {}
    states = scheduler.states({successor.execution_id: request.actor})
    assert states[successor.execution_id]["scheduler"]["queue_reason"] == "session_binding"
    durable_tasks.run_binding(execution_id, row["payload"])
    durable_tasks.run_binding(execution_id, row["payload"])
    assert scheduler.snapshot(execution_id)["result"]["session_binding"] == "completed"
    if not ack_first:
        assert scheduler.snapshot(execution_id)["request"]["prompt"] == "start"
        scheduler.acknowledge(execution_id, actor=request.actor)
    with scheduler.changes.connect() as connection:
        assert connection.execute("SELECT request_json FROM executions WHERE execution_id=%s",
                                  (execution_id,)).fetchone()["request_json"] == {}
    assert SessionManager().provider_binding("test:recover")["backend_session_id"] == "session-1"
    assert scheduler.claim(worker_id=WORKER_ID, capabilities=["agent_session:codex"])["claimed"]


def test_codex_child_projection_gap_replays_exact_native_turn():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from management_portal.execution.providers.codex.turn_run import CodexTurnRun

    run = object.__new__(CodexTurnRun)
    run.incomplete_child_turns = {}
    run.provider_recovery_state = {}
    run.persist_recovery_state = Mock()
    run._observe_event = Mock(side_effect=ValueError("projection failed"))
    run.session = SimpleNamespace(thread_id="root", route=SimpleNamespace(account_id="one"), client=Mock())
    run.backend = SimpleNamespace(provider_id="codex")
    run.context = Mock()
    event = {"method": "subagent/event", "params": {"traceKey": "child", "ancestorTraceKeys": ["parent"],
             "parentToolUseId": "spawn", "event": {"method": "item/started", "params": {"turnId": "turn-1"}}}}
    with pytest.raises(ValueError):
        run.observe_event(event)
    assert run.incomplete_child_turns["child:turn-1"]["ancestorTraceKeys"] == ["parent"]
    run.session.client.read_turn.return_value = {"status": "completed", "items": [{"id": "native-item"}]}
    run._import_incomplete_child_turns()
    run.session.client.read_turn.assert_called_once_with("child", "turn-1")
    restored = run.context.observe_provider_event.call_args.args[0]["params"]
    assert restored["ancestorTraceKeys"] == ["parent"]
    assert restored["event"]["params"]["item"]["id"] == "native-item"
    assert not run.incomplete_child_turns


def test_worker_retries_unknown_usage_with_the_same_event_id():
    import threading
    import time
    from types import SimpleNamespace
    from unittest.mock import Mock
    from management_portal.execution.transport import ExecutionResponseUnknown
    from management_portal.execution.worker import _ClaimedExecution

    worker = object.__new__(_ClaimedExecution)
    worker.execution_id, worker.claim_token = "execution-1", "claim"
    worker.ownership_lost = threading.Event()
    worker.lease_deadline = time.monotonic() + 5
    worker._event_lock = threading.Lock()
    scheduler = Mock()
    scheduler.emit.side_effect = [ExecutionResponseUnknown("lost response"), None]
    worker._worker = SimpleNamespace(scheduler=scheduler)
    worker._emit_event("token_usage_delta", {"event_id": "request-42", "usage": {"input_tokens": 7}})
    first, second = scheduler.emit.call_args_list
    assert first == second and first.args[-1]["event_id"] == "request-42"
