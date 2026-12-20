"""An account's cooldown starts at successful dispatch, never at enqueue.

:module: execution.service
:design: decision_8ac0b5a6c0e5
"""

import uuid
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler
from tests.support.scheduler_lock_free_admission_test_support import PausedClaim, claim_within

CAPABILITIES = ["agent_session:codex"]
pytestmark = pytest.mark.usefixtures("registered_execution_defaults")


@pytest.fixture
def paced(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("time.time", lambda: clock[0])
    scheduler = Scheduler(capacity_limits={"codex:zero": 10, "codex:one": 10})
    for worker in ("worker-a", "worker-b"):
        scheduler.register_worker(worker_id=worker, build_id="test", capabilities=CAPABILITIES)
    return scheduler, clock


def submit(scheduler, *, route="zero", binding=""):
    request = ExecutionRequest.new(
        actor="alice", prompt="countdown", service_type="agent_session",
        provider="codex", operation="turn",
        session=SessionOptions(mode="persistent", binding_id=binding or f"resident:{uuid.uuid4().hex}", backend_route_id=route),
    )
    scheduler.submit(request)
    return request


def claim(scheduler):
    return scheduler.claim(worker_id="worker-b", capabilities=CAPABILITIES)


def dispatch(scheduler, key="codex:zero"):
    return scheduler.health()["dispatch_interval"]["partitions"].get(key)


def test_idle_expired_and_remaining_countdown_do_not_resample_at_enqueue(paced, monkeypatch):
    scheduler, clock = paced
    samples = []

    def interval(low, high):
        samples.append((low, high))
        return 4.0

    monkeypatch.setattr('management_portal.execution.scheduler.capacity.random.uniform', interval)
    first = submit(scheduler)
    assert samples == []
    assert claim(scheduler)["execution"]["execution_id"] == first.execution_id
    assert samples == [(2.0, 6.0)]
    original = dispatch(scheduler)
    clock[0] = 1002.5
    second = submit(scheduler)
    for _ in range(3):
        assert claim(scheduler) == {"claimed": False, "reason": "dispatch_interval"}
    assert dispatch(scheduler)["remaining_seconds"] == 1.5
    assert dispatch(scheduler)["next_dispatch_at"] == original["next_dispatch_at"]
    assert len(samples) == 1
    clock[0] = 1004.0
    assert claim(scheduler)["execution"]["execution_id"] == second.execution_id
    clock[0] = 1100.0
    third = submit(scheduler)
    assert len(samples) == 2
    assert claim(scheduler)["execution"]["execution_id"] == third.execution_id
    assert dispatch(scheduler)["remaining_seconds"] == 4
    assert len(samples) == 3


@pytest.mark.parametrize("delay", ["deferred", "dispatch_interval"])
def test_deadline_crossed_between_admission_and_wait_is_not_lost(paced, monkeypatch, delay):
    scheduler, clock = paced
    if delay == "dispatch_interval":
        scheduler.configure_capacity("codex:zero", 10, 4, 4, actor="admin")
        submit(scheduler)
        assert claim(scheduler)["claimed"]
    target = submit(scheduler)
    if delay == "deferred":
        with scheduler.changes.connect() as connection:
            connection.execute("UPDATE executions SET available_at=to_timestamp(%s) WHERE execution_id=%s",
                               (1004, target.execution_id))
            connection.commit()

    attempt = scheduler.claims.claim
    def cross_deadline(**kwargs):
        result = attempt(**kwargs)
        if clock[0] == 1000:
            assert result == {"claimed": False, "reason": delay}
            clock[0] = 1004
        return result

    waits = []
    monkeypatch.setattr(scheduler.claims, "claim", cross_deadline)
    monkeypatch.setattr(scheduler.changes, "change_notifications", nullcontext)
    monkeypatch.setattr(scheduler.changes, "wait_for_change_signal",
                        lambda kind, seen, timeout: waits.append(timeout))
    result = scheduler.claim_wait(worker_id="worker-b", capabilities=CAPABILITIES, timeout_seconds=30)
    assert result["execution"]["execution_id"] == target.execution_id
    assert sum(waits) <= 0.05


def test_idle_wait_reuses_claim_read_and_rechecks_even_with_a_silent_listener(paced, monkeypatch):
    scheduler, _clock = paced
    changes = scheduler.changes
    monkeypatch.setattr(changes, "change_notifications", nullcontext)
    monkeypatch.setattr(changes, "listening", True)
    connections = Mock(wraps=changes.connect)
    monkeypatch.setattr(changes, "connect", connections)
    def on_wait(kind, seen, timeout):
        assert 0 < timeout <= 5
        assert connections.call_count == 1
        changes.stop_waits()

    monkeypatch.setattr(changes, "wait_for_change_signal", on_wait)
    result = scheduler.claim_wait(worker_id="worker-b", capabilities=CAPABILITIES, timeout_seconds=30)
    assert result == {"claimed": False, "reason": "service_closing"}


@pytest.mark.parametrize("prior_dispatch", [False, True], ids=["first", "expired"])
def test_same_account_rechecks_stale_admission_before_dispatch(paced, monkeypatch, prior_dispatch):
    scheduler, clock = paced
    if prior_dispatch:
        submit(scheduler)
        assert claim(scheduler)["claimed"]
        clock[0] = 1010.0
    submit(scheduler)
    submit(scheduler)
    # worker-a has already read ready when worker-b commits its dispatch.
    with PausedClaim(scheduler, monkeypatch, "admission", "fair_queue_order") as paused:
        assert claim(scheduler)["claimed"]
    assert paused.result == {"claimed": False, "reason": "dispatch_interval"}


def test_rerouted_candidate_needs_new_admission_before_dispatch(paced, monkeypatch):
    """改派排队任务后，旧候选不能绕过目标账号的冷却或消耗原账号的派发窗口。"""
    scheduler, clock = paced
    submit(scheduler, route="one")
    assert claim(scheduler)["claimed"]
    deadline = dispatch(scheduler, "codex:one")["next_dispatch_at"]
    target = submit(scheduler)
    with PausedClaim(scheduler, monkeypatch, "admission", "fair_queue_order") as paused:
        scheduler.reassign_queued_route(target.execution_id, actor="alice", backend_route_id="one")
    assert paused.result["claimed"] is False
    assert scheduler.snapshot(target.execution_id)["scheduler"]["attempts"] == 0
    assert claim(scheduler)["reason"] == "dispatch_interval"
    assert not dispatch(scheduler)
    assert dispatch(scheduler, "codex:one")["next_dispatch_at"] == deadline
    clock[0] = deadline + 1
    claimed = claim(scheduler)["execution"]
    assert claimed["execution_id"] == target.execution_id
    assert claimed["request"]["session"]["backend_route_id"] == "one"
    assert claimed["attempts"] == 1


def test_requeued_candidate_respects_new_recovery_delay(paced, monkeypatch):
    """另一个 Worker 领取后延迟重排，旧候选不能提前接管恢复点。"""
    scheduler, clock = paced
    scheduler.configure_capacity("codex:zero", 10, 0, 0, actor="admin")
    target = submit(scheduler)
    with PausedClaim(scheduler, monkeypatch, "admission", "fair_queue_order") as paused:
        first = claim(scheduler)
        owner = {"worker_id": "worker-b", "claim_token": first["claim_token"]}
        scheduler.start(target.execution_id, **owner)
        scheduler.checkpoint(target.execution_id, **owner, checkpoint={
            "resumable": True, "backend_session_id": "thread-existing", "turn_id": "turn-existing",
        })
        scheduler.requeue_claim(target.execution_id, **owner, reason="busy", retry_after_seconds=20)
    assert paused.result == {"claimed": False, "reason": "deferred"}
    assert scheduler.snapshot(target.execution_id)["scheduler"]["attempts"] == 1
    clock[0] += 20
    resumed = claim(scheduler)["execution"]
    assert resumed["attempts"] == 2
    assert resumed["checkpoint"]["turn_id"] == "turn-existing"


def test_successful_claim_records_the_account_it_reserved(paced, monkeypatch):
    scheduler, _clock = paced
    submit(scheduler)
    # A live catalog refresh after the reservation must not redirect the
    # countdown to a different, unlocked account.
    reserve = scheduler.capacity.try_dispatch
    def reserve_then_refresh(connection, key):
        assert key == "codex:zero"
        assert reserve(connection, key)
        monkeypatch.setattr(scheduler.capacity, "capacity_key", lambda request: "codex:one")
        return True

    monkeypatch.setattr(scheduler.capacity, "try_dispatch", reserve_then_refresh)
    assert claim(scheduler)["claimed"]
    with scheduler.changes.connect() as connection:
        rows = connection.execute("SELECT capacity_key FROM capacity_dispatch_state").fetchall()
    assert [row["capacity_key"] for row in rows] == ["codex:zero"]


def test_account_inflight_lock_skips_without_blocking_other_accounts(paced, monkeypatch):
    scheduler, _clock = paced
    submit(scheduler)
    with PausedClaim(scheduler, monkeypatch, "capacity", "reserve_capacity_dispatch") as paused:
        submit(scheduler)
        same, _ = claim_within(scheduler, 3)
        assert same == {"claimed": False, "reason": "dispatch_interval"}
        independent = submit(scheduler, route="one")
        other, _ = claim_within(scheduler, 3)
        assert other["claimed"]
        assert other["execution"]["execution_id"] == independent.execution_id
    assert paused.result["claimed"]
    assert dispatch(scheduler)["remaining_seconds"] > 0
    assert dispatch(scheduler, "codex:one")["remaining_seconds"] > 0


@pytest.mark.parametrize("blocked", ["binding", "capacity", "cancelled"])
def test_unsuccessful_claim_does_not_restart_elapsed_cooldown(paced, blocked):
    scheduler, clock = paced
    if blocked == "capacity":
        scheduler.configure_capacity("codex:zero", 1, 2, 6, actor="admin")
    submit(scheduler, binding="resident:occupied")
    assert claim(scheduler)["claimed"]
    previous = dispatch(scheduler)
    clock[0] = 1010.0
    request = submit(scheduler, binding="resident:occupied" if blocked == "binding" else "")
    if blocked == "cancelled":
        scheduler.cancel(request.execution_id, actor=request.actor)
    assert not claim(scheduler)["claimed"]
    current = dispatch(scheduler)
    assert current["last_dispatched_at"] == previous["last_dispatched_at"]
    assert current["next_dispatch_at"] == previous["next_dispatch_at"]
    assert current["remaining_seconds"] == 0


def test_failed_claim_transaction_rolls_back_execution_and_cooldown(paced, monkeypatch):
    scheduler, _clock = paced
    request = submit(scheduler)
    original = scheduler.changes.event

    def fail(*args, **kwargs):
        raise RuntimeError("abort before commit")

    monkeypatch.setattr(scheduler.changes, "event", fail)
    with pytest.raises(RuntimeError, match="abort before commit"):
        claim(scheduler)
    assert dispatch(scheduler) is None
    monkeypatch.setattr(scheduler.changes, "event", original)
    assert claim(scheduler)["execution"]["execution_id"] == request.execution_id


def test_cooldown_starts_after_claim_preparation_not_before(paced, monkeypatch):
    scheduler, clock = paced
    submit(scheduler)
    original = scheduler.claims._claim_candidate

    def delayed(*args, **kwargs):
        clock[0] += 10
        return original(*args, **kwargs)

    monkeypatch.setattr(scheduler.claims, "_claim_candidate", delayed)
    assert claim(scheduler)["claimed"]
    assert dispatch(scheduler)["remaining_seconds"] >= 2


def test_lost_worker_interrupt_does_not_consume_or_wait_for_cooldown(paced):
    scheduler, clock = paced
    request = submit(scheduler)
    claimed = claim(scheduler)
    owner = {"worker_id": "worker-b", "claim_token": claimed["claim_token"]}
    scheduler.start(request.execution_id, **owner)
    previous = dispatch(scheduler)
    clock[0] += 1
    # Only the isolated fixture DB is touched: simulate an expired lease while
    # the account's dispatch countdown is still positive.
    with scheduler.changes.connect() as connection:
        connection.execute(
            "UPDATE executions SET lease_expires_at='epoch' WHERE execution_id=%s",
            (request.execution_id,),
        )
        connection.commit()
    assert scheduler.maintain()["recovered_expired_leases"] == 1
    interrupted = claim(scheduler)
    assert interrupted["claimed"]
    assert interrupted["execution"]["execution_id"] == request.execution_id
    assert interrupted["execution"]["checkpoint"]["abandoned"]["status"] == "failed"
    assert dispatch(scheduler)["next_dispatch_at"] == previous["next_dispatch_at"]
    assert dispatch(scheduler)["last_dispatched_at"] == previous["last_dispatched_at"]


def test_rejected_candidates_on_one_account_only_probe_its_window_once(paced, monkeypatch):
    scheduler, _clock = paced
    for _ in range(12):
        submit(scheduler)
    submit(scheduler, route="one")
    attempted = []
    original = scheduler.capacity.try_dispatch

    def blocked(connection, key):
        attempted.append(key)
        return False if key == "codex:zero" else original(connection, key)

    monkeypatch.setattr(scheduler.capacity, "try_dispatch", blocked)
    assert claim(scheduler)["execution"]["request"]["session"]["backend_route_id"] == "one"
    assert attempted.count("codex:zero") <= 1
