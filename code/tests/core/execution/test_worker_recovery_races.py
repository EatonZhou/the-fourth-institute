"""Worker ownership, cancellation and receipt loss against the scheduler database.

:module: execution.service
"""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.execution.contracts import ExecutionRequest, ExecutionResult, SessionOptions
from management_portal.execution.runtime import ExecutionRuntime
from management_portal.execution.scheduler.rows import ClaimFenced
from management_portal.execution.scheduler.service import Scheduler, SchedulerClient
from management_portal.execution.transport import ExecutionResponseUnknown
from management_portal.execution.worker import ExecutionWorker
from tests.support.execution_layer_test_support import _close, _stack
from tests.support.execution_planned_handover_test_support import accepted_checkpoint


@pytest.fixture
def stack(tmp_path, monkeypatch):
    # The local service only needs its scheduler and RPCs for these races.
    monkeypatch.setattr("management_portal.execution.accounts.monitor.AccountMonitor.start", lambda self: None)
    store, server, thread, client, service = _stack(tmp_path)
    try:
        item = ExecutionRequest.new(
            actor="sample_admin", prompt="one input", provider="codex",
            service_type="agent_session", operation="turn",
            session=SessionOptions(mode="stateless", backend_route_id="zero"),
        )
        scheduler = SchedulerClient(worker_id="old", build_id="test-build",
                                    capabilities=[item.capability], service_client=client)
        scheduler.register()
        yield store, service, scheduler, item
    finally:
        _close(server, thread)


def expire(store, execution_id):
    with store.changes.connect() as connection:
        connection.execute("UPDATE executions SET lease_expires_at=to_timestamp(1) WHERE execution_id=%s",
                           (execution_id,))
        connection.commit()
    store.maintain()


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("cancel_first", [False, True])
def test_worker_reports_committed_outcome_when_cancel_races_finish(stack, monkeypatch, failure, cancel_first):
    """在真实终态事务两侧插入取消，调用方、Worker 和长期记录应观察到同一结果。"""
    store, service, scheduler, item = stack
    service.submit(item)
    runtime = Mock()
    runtime.execute.return_value = SimpleNamespace(output={"message": "done"}, backend_session_id="",
                                                   backend_route_id="zero", usage={})
    if failure:
        runtime.execute.side_effect = RuntimeError("provider failed")
    finish = scheduler.finish

    def competing_finish(result, token):
        if cancel_first:
            service.cancel(item.execution_id, actor=item.actor)
        reply = finish(result, token)
        if not cancel_first:
            service.cancel(item.execution_id, actor=item.actor)
        return reply

    monkeypatch.setattr(scheduler, "finish", competing_finish)
    worker = ExecutionWorker(build_id="test-build", worker_id="old", scheduler=scheduler, runtime=runtime)
    outcome = worker.execute_claim(worker.claim(wait_seconds=0.1))
    expected = "cancelled" if cancel_first else ("failed" if failure else "completed")
    snapshot = store.snapshot(item.execution_id)
    assert service.record(item.execution_id, actor=item.actor)["status"] == snapshot["status"] == expected
    assert outcome["status"] == expected
    assert outcome["result"] == snapshot["result"]
    runtime.execute.assert_called_once()


def test_lost_finish_reply_after_cancellation_does_not_repeat_provider_or_terminal(stack, monkeypatch):
    """取消先提交且终态回执丢失时，只能重试原令牌的终态写入。"""
    store, service, scheduler, item = stack
    service.submit(item)
    runtime = Mock()
    runtime.execute.return_value = SimpleNamespace(output={"message": "late"}, backend_session_id="",
                                                   backend_route_id="zero", usage={})
    finish = scheduler.finish
    attempts = []

    def drop_committed_reply(result, token):
        attempts.append((result, token))
        if len(attempts) == 1:
            service.cancel(item.execution_id, actor=item.actor)
            finish(result, token)
            raise ExecutionResponseUnknown("lost terminal receipt")
        return finish(result, token)

    monkeypatch.setattr(scheduler, "finish", drop_committed_reply)
    worker = ExecutionWorker(build_id="test-build", worker_id="old", scheduler=scheduler, runtime=runtime)
    outcome = worker.execute_claim(worker.claim(wait_seconds=0.1))
    assert outcome["status"] == "claim_lost"
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    runtime.execute.assert_called_once()
    store.maintain()
    snapshot = store.snapshot(item.execution_id)
    assert snapshot["status"] == snapshot["result"]["status"] == "cancelled"
    terminal = [event["type"] for event in snapshot["events"]
                if event["type"] in {"completed", "cancelled", "failed"}]
    assert terminal == ["cancelled"]
    assert not worker.claim(wait_seconds=0.1)["claimed"]


@pytest.mark.parametrize("recovering", [False, True])
def test_cancelled_start_never_sends_input_while_control_wait_is_delayed(stack, monkeypatch, recovering):
    """控制通知延迟时，开始回执中已有的取消也应阻止首次调用。"""
    _, service, scheduler, item = stack
    service.submit(item)
    owned = scheduler.claim(wait_seconds=0.1)
    if recovering:
        token = owned["claim_token"]
        scheduler.start(item.execution_id, token)
        scheduler.checkpoint(item.execution_id, token, accepted_checkpoint())
        scheduler.requeue(item.execution_id, token, "handover")
        owned = scheduler.claim(wait_seconds=0.1)
    service.cancel(item.execution_id, actor=item.actor)
    runtime = Mock()
    runtime.execute.side_effect = AssertionError("cancelled input reached runtime")
    delayed = threading.Event()
    monkeypatch.setattr(scheduler, "wait_for_control", lambda *a, **kw: delayed.wait(0.05) or {})
    worker = ExecutionWorker(build_id="test-build", worker_id="old", scheduler=scheduler, runtime=runtime)
    outcome = worker.execute_claim(owned)
    runtime.execute.assert_not_called()
    if recovering:
        assert outcome["status"] == "requeued"
        interrupt = scheduler.claim(wait_seconds=0.1)
        assert interrupt["execution"]["checkpoint"]["abandoned"]["status"] == "cancelled"
    else:
        assert outcome["status"] == "cancelled"


def test_cancelled_deferred_turn_is_immediately_claimable_for_interrupt(stack, tmp_path):
    """用户停止后无需等待恢复退避，接任者只中断原轮次。"""
    store, service, scheduler, item = stack
    service.submit(item)
    token = scheduler.claim(wait_seconds=0.1)["claim_token"]
    scheduler.start(item.execution_id, token)
    scheduler.checkpoint(item.execution_id, token, accepted_checkpoint())
    scheduler.requeue(item.execution_id, token, "backoff", retry_after_seconds=3600)
    assert store.snapshot(item.execution_id)["scheduler"]["queue_reason"] == "deferred"
    service.cancel(item.execution_id, actor=item.actor)
    provider = Mock(provider_id="codex")
    runtime = ExecutionRuntime(agent_providers={"codex": provider}, state_root=tmp_path / "runtime")
    worker = ExecutionWorker(build_id="test-build", worker_id="old", scheduler=scheduler, runtime=runtime)
    owned = worker.claim(wait_seconds=0.1)
    assert owned["claimed"], owned
    assert worker.execute_claim(owned)["status"] == "cancelled"
    provider.execute.assert_not_called()
    provider.interrupt.assert_called_once()
    assert provider.interrupt.call_args.kwargs["turn_id"] == accepted_checkpoint()["turn_id"]


def test_reclaimed_execution_cannot_authorize_old_start_reply(stack, monkeypatch):
    """开始事务提交后、读取回执前，同一 Worker 已用新令牌取走中断任务。"""
    store, service, scheduler, item = stack
    service.submit(item)
    old = scheduler.claim(wait_seconds=0.1)
    snapshot = store.views.snapshot
    replacements = []

    def take_over(execution_id, **kwargs):
        # Let the start commit, then run the next generation before the
        # original start RPC reads back the row. Even its worker ID matches.
        monkeypatch.setattr(store.views, "snapshot", snapshot)
        expire(store, execution_id)
        new = store.claim(worker_id="old", capabilities=[item.capability])
        replacements.append(new)
        store.start(execution_id, worker_id="old", claim_token=new["claim_token"])
        return snapshot(execution_id, **kwargs)

    monkeypatch.setattr(store.views, "snapshot", take_over)
    delayed = threading.Event()
    monkeypatch.setattr(scheduler, "wait_for_control", lambda *a, **kw: delayed.wait(0.05) or {})
    runtime = Mock()
    runtime.execute.side_effect = AssertionError("stale start reached runtime")
    worker = ExecutionWorker(build_id="test-build", worker_id="old", scheduler=scheduler, runtime=runtime)
    outcome = worker.execute_claim(old)
    assert replacements[0]["claim_token"] != old["claim_token"]
    assert replacements[0]["execution"]["checkpoint"]["abandoned"]["status"] == "failed"
    assert outcome["status"] == "claim_lost"
    runtime.execute.assert_not_called()
    runtime.interrupt.assert_not_called()


@pytest.mark.parametrize("cancelled", [False, True])
def test_lost_submission_reply_then_expiry_after_provider_completion(stack, tmp_path, monkeypatch, cancelled):
    """丢弃提交回执，完成检查点后令租约到期，重建调度器并注入旧代迟到结果。"""
    store, service, scheduler, item = stack
    submit = service.client.request
    admissions = []

    def drop_first_reply(method, *args, **kwargs):
        reply = submit(method, *args, **kwargs)
        if method == "execution.submit":
            admissions.append(reply["execution_id"])
            if len(admissions) == 1:
                raise ExecutionResponseUnknown("committed, response dropped")
        return reply

    monkeypatch.setattr(service.client, "request", drop_first_reply)
    service.submit(item)
    eid = item.execution_id
    assert admissions == [eid, eid]
    assert [event["type"] for event in store.snapshot(eid)["events"]].count("queued") == 1
    token = scheduler.claim(wait_seconds=0.1)["claim_token"]
    scheduler.start(eid, token)
    scheduler.checkpoint(eid, token, {**accepted_checkpoint(), "provider_completed": True,
                                      "output": {"message": "already done"}})
    if cancelled:
        service.cancel(eid, actor=item.actor)
    restarted = Scheduler(dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    expire(restarted, eid)
    provider = Mock(provider_id="codex")
    runtime = ExecutionRuntime(agent_providers={"codex": provider}, state_root=tmp_path / "runtime")
    new = SchedulerClient(worker_id="new", build_id="test-build", capabilities=[item.capability],
                          service_client=service.client)
    new.register()
    claim = new.claim(wait_seconds=0.1)
    assert claim["claimed"] == (not cancelled)
    late = ExecutionResult(execution_id=eid, status="failed", error="stale")
    with pytest.raises(ClaimFenced):
        store.finish(late, worker_id="old", claim_token=token)
    if not cancelled:
        worker = ExecutionWorker(build_id="test-build", worker_id="new", scheduler=new, runtime=runtime)
        assert worker.execute_claim(claim)["status"] == "completed"
        assert restarted.snapshot(eid)["result"]["output"] == {"message": "already done"}
    with pytest.raises(ClaimFenced):
        store.finish(late, worker_id="old", claim_token=token)
    assert service.record(eid, actor=item.actor)["status"] == ("cancelled" if cancelled else "completed")
    assert not new.claim(wait_seconds=0.1)["claimed"]
    provider.interrupt.assert_not_called()
    provider.execute.assert_not_called()
