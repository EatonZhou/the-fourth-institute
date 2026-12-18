"""Worker input delivery and lease renewal have independent clocks."""
from unittest.mock import Mock

from management_portal.execution import worker


def test_draining_owner_forwards_pending_inject_once_until_handover():
    host = Mock()
    host.shutdown_requested.return_value = True
    host.scheduler.prepare_handover.return_value = {"ready": False}
    host.scheduler.wait_for_control.return_value = {
        "handover_requested": True, "turn_controls": [{"control_id": "correction"}],
    }
    active = worker._ClaimedExecution(host, {"execution": {"execution_id": "exec"}, "claim_token": "owner"},
                                      lease_seconds=12)
    active.heartbeat_stop.wait = Mock(return_value=False)
    assert not active._heartbeat_once(4)
    assert active._next_turn_control() == {"control_id": "correction"}
    assert not active._heartbeat_once(4)
    assert active._next_turn_control() is None
    host.scheduler.prepare_handover.return_value = {"ready": True, "interrupt_required": False}
    assert active._heartbeat_once(4)
    assert active._next_turn_control() is None


def test_controls_wake_worker_without_renewing_its_lease(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(worker.time, "monotonic", lambda: clock[0])
    host = Mock()
    host.shutdown_requested.return_value = False
    active = worker._ClaimedExecution(host, {"execution": {"execution_id": "exec"}, "claim_token": "owner"},
                                     lease_seconds=12)
    def wait(*args, held_control_ids, timeout_seconds):
        if not held_control_ids:
            clock[0] += 1
            return {"turn_controls": [{"control_id": "first"}]}
        assert held_control_ids == ("first",)
        assert timeout_seconds == 3
        clock[0] += timeout_seconds
        return {}
    host.scheduler.wait_for_control.side_effect = wait
    host.scheduler.heartbeat.return_value = {}
    assert not active._heartbeat_once(4)
    host.scheduler.heartbeat.assert_not_called()
    assert active._next_turn_control() == {"control_id": "first"}
    assert not active._heartbeat_once(4)
    host.scheduler.heartbeat.assert_called_once_with("exec", "owner", 12)
    assert active.lease_deadline == 116


def test_monitor_does_not_schedule_disabled_or_expired_accounts(monkeypatch):
    from types import SimpleNamespace
    from management_portal.execution.accounts import monitor, registrations
    accounts = [SimpleNamespace(provider="claude", kind="subscription_login",account_id=k)
                for k in ("active","disabled","expired","new")]
    owner = monitor.AccountMonitor.__new__(monitor.AccountMonitor)
    owner.accounts = Mock()
    owner.accounts.accounts.return_value = accounts
    owner._login_store = Mock()
    owner._login_store.login_states.return_value = {"expired": "login_expired"}
    monkeypatch.setattr(registrations, "disabled_account_ids", lambda ids: {"disabled"})
    assert [a.account_id for a in owner._observable_accounts()] == ["active", "new"]
    owner._login_store.login_states.return_value = {"expired": "logged_in"}
    assert [a.account_id for a in owner._observable_accounts()] == ["active", "expired", "new"]


def test_missing_account_survives_operation_transport():
    import pytest
    from management_common.operation.errors import failure_payload, remote_failure
    from management_portal.execution.accounts.types import AccountChoiceRequired, DefaultAccountUnavailable
    from management_portal.society_service.transport import SocietyServiceClient
    original = AccountChoiceRequired("尚未选择执行账号")
    assert isinstance(original, DefaultAccountUnavailable)
    failure = remote_failure(failure_payload(original))
    with pytest.raises(AccountChoiceRequired) as received:
        SocietyServiceClient._raise_domain_error(failure)
    assert received.value.code == "execution_account_required"
    assert received.value.details == {"retryable": False}
