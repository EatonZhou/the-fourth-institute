"""A usage rejection keeps the input queued; its task switches accounts or reports a blocked steward.

:module: resident.session
:importance: P1
:aspects: functional, behavior
"""

import pytest

from management_portal.society_service.family import role_intake as family_quota
from management_portal.society_service.resident import (account_policy, input_queue_domain, quota_rejection,
                                                        record_domain as records, restart_domain as restart,
                                                        work_recovery as recovery)
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.family_test_support import set_role
from tests.support.resident_quota_recovery_switch_test_support import _record, recover, rejected  # noqa: F401
from tests.support.resident_work_recovery_test_support import _account, _failed, run_input_recovery
from tests.support.team_workflow_test_support import team  # noqa: F401


def _steward(team, rid):
    set_role(team.source["resident_id"], family_id="fbi_quota", actor=ACTOR)
    set_role(rid, family_id="fbi_quota", role="steward", actor=ACTOR)
    input_queue_domain.commit_resident_intake_state(_record(team.source["resident_id"]), "open")


def test_rejected_input_stays_queued_and_switches_on_its_closed_intake(rejected):
    f = rejected
    record = _record(f.rid)
    transition = record["intake_transition_id"]
    assert transition.startswith("quota:rejected:") and record["intake_open"] is False
    assert recover(f) == 5
    (target, actor, payload), kwargs = f.calls[0]
    assert target == actor == f.rid
    assert (payload["target_provider"], payload["target_account"]) == ("codex", "two")
    assert restart._requested_restart(payload) == ("switch_account", "preserve")
    assert payload["idempotency_key"] == "switch:" + transition
    assert kwargs == {"portal_reason": "quota_switch", "intake_transition_id": transition}
    assert recovery.latest_failed_input(_record(f.rid)) == {}


@pytest.mark.parametrize("used_up", [True, False])
def test_manual_switch_rechecks_original_rejection_before_observer(rejected, used_up):
    from management_portal.society_service import resident_quota_intake as observer
    f = rejected
    record = _record(f.rid)
    record["backend_route_id"] = "two"
    records.save_resident_record(record, commit_configuration=True)
    f.accounts[1]["quota_reserve"]["used_up"] = used_up
    observer.recheck_quota_closed_intake(_record(f.rid), account_switched=True)
    assert _record(f.rid)["intake_open"] is (not used_up)
    assert f.calls == []


def test_concurrent_unbound_route_change_retries_original_rejection(rejected, monkeypatch):
    f = rejected
    record = _record(f.rid)
    record["backend_route_id"] = "two"
    records.save_resident_record(record, commit_configuration=True)
    original_lock = records.state_lock
    def change_before_lock(rid):
        record = _record(rid)
        record["backend_route_id"] = "one"
        records.save_resident_record(record, commit_configuration=True)
        return original_lock(rid)
    monkeypatch.setattr(records, "state_lock", change_before_lock)
    assert recover(f) == 1
    assert _record(f.rid)["intake_open"] is False


def test_disabled_switch_waits_for_quota_without_migrating(rejected):
    f = rejected
    record = _record(f.rid)
    record["execution_settings"]["auto_switch_on_quota"] = False
    records.save_resident_record(record, commit_configuration=True)
    assert recover(f) == 60
    assert f.calls == []
    assert _record(f.rid)["intake_open"] is False


def test_enabling_switch_recovers_a_checkpointed_quota_failure(team, monkeypatch):
    from management_portal.society_service import resident_quota_intake as observer
    from management_portal.society_service.resident import catalog, conversation_stream, input_recovery
    from management_portal.society_service.domain_ports import resident_domain_port

    rid, mid = _failed(team, monkeypatch, error="usage limit")
    repo = conversation_stream.get_repository()
    repo.set_input_state(rid, mid, "failed", error={"code": "provider_usage_limit"})
    record = _record(rid)
    record["backend_route_id"] = "one"
    record["execution_settings"]["auto_switch_on_quota"] = False
    records.save_resident_record(record, commit_configuration=True)
    input_queue_domain.commit_resident_intake_state(_record(rid), "closed", quota_close=True)
    monkeypatch.setattr(resident_domain_port, "requeue", input_recovery.requeue)
    calls = []
    def switch(*args, **kwargs):
        assert repo.input_state(rid, mid)["state"] == "queued"
        assert _record(rid)["intake_open"] is False
        calls.append((args, kwargs))
        return {"status": "accepted"}
    monkeypatch.setattr(restart, "restart_resident_session", switch)
    source = _account("codex", "one", 0)
    accounts = [source, _account("codex", "two", 85)]
    record = _record(rid)
    record["execution_settings"]["auto_switch_on_quota"] = True
    records.save_resident_record(record, commit_configuration=True)
    record = _record(rid)
    assert observer._migrate_closed(catalog.get_catalog(), record, record["execution_settings"], source, accounts)
    assert len(calls) == 1
    assert calls[0][0][2]["target_account"] == "two"
    assert recovery.recovery_entry(_record(rid), mid)["attempts"] == 1


def test_no_candidate_keeps_the_binding(rejected):
    f = rejected
    f.accounts[1]["enabled"] = False
    f.accounts[1]["quota_reserve"].update(remaining=5, windows=[{"window": "seven_day", "remaining_percent": 5}])
    assert recover(f) == 60
    assert f.calls == []
    assert _record(f.rid)["backend_route_id"] == "one"


def test_switch_follows_the_configured_account_order(rejected):
    f = rejected
    f.accounts.extend([_account("codex", "three", 90), _account("codex", "four", 60)])
    record = _record(f.rid)
    record["execution_settings"]["quota_account_order"] = ["codex_four", "codex_three"]
    records.save_resident_record(record, commit_configuration=True)
    assert recover(f) == 5
    (_, _, payload), _ = f.calls[0]
    assert payload["target_account"] == "four"


def test_settings_changed_during_selection_prevent_the_switch(rejected, monkeypatch):
    f = rejected
    choose = account_policy.migration_target_options

    def concurrent_update(*args, **kwargs):
        options = choose(*args, **kwargs)
        record = _record(f.rid)
        record["execution_settings"]["auto_switch_on_quota"] = False
        records.save_resident_record(record, commit_configuration=True)
        return options

    monkeypatch.setattr(account_policy, "migration_target_options", concurrent_update)
    assert recover(f) == 60
    assert f.calls == []


def test_interrupted_switch_retries_with_the_same_request(rejected, monkeypatch):
    f = rejected
    payloads = []

    def interrupted(*args, **kwargs):
        payloads.append(dict(args[2]))
        if len(payloads) == 1:
            raise RuntimeError("simulated service interruption")
        return {"status": "accepted"}

    monkeypatch.setattr(restart, "restart_resident_session", interrupted)
    with pytest.raises(RuntimeError):
        recover(f)
    assert recover(f) == 5
    assert payloads[0] == payloads[1]


def test_steward_switches_without_its_model_or_a_close_switch(team, rejected):
    f = rejected
    _steward(team, f.rid)
    record = _record(f.rid)
    assert not record["execution_settings"].get("switch_on_quota_close")
    assert recover(f) == 5
    (target, _, payload), kwargs = f.calls[0]
    assert target == f.rid and payload["target_account"] == "two"
    assert kwargs["portal_reason"] == "quota_switch"


def test_steward_without_switch_reports_the_blocked_input(team, rejected, monkeypatch):
    f = rejected
    _steward(team, f.rid)
    record = _record(f.rid)
    record["execution_settings"]["auto_switch_on_quota"] = False
    records.save_resident_record(record, commit_configuration=True)
    notices = []
    monkeypatch.setattr(recovery, "_notify_steward_blocked",
                        lambda record, message_id, reason: notices.append((record["resident_id"], message_id, reason)))
    assert recover(f) == 60
    assert f.calls == [] and notices == [(f.rid, f.mid, "执行账号额度已用尽")]


def test_observed_quota_after_the_rejection_reopens_intake(rejected):
    f = rejected
    import time
    f.accounts[0]["quota_reserve"].update(used_up=False, remaining=50, observed_at=time.time(), fresh=True,
                                          windows=[{"window": "seven_day", "remaining_percent": 50}])
    assert recover(f) is None
    assert f.calls == []
    assert _record(f.rid)["intake_open"] is True


def test_bounded_recovery_exhaustion_is_manual_not_an_infinite_retry(team, monkeypatch):
    rid, mid = _failed(team, monkeypatch, "You've hit your weekly limit")
    recovery.set_recovery_entry(_record(rid), mid, attempts=2)
    calls = []
    monkeypatch.setattr(restart, "restart_resident_session", lambda *a, **k: calls.append(a))
    assert run_input_recovery(rid, mid) == 0
    assert calls == []


@pytest.mark.parametrize(("status", "state", "reason"), [
    ("accepted", "switching", "quota_switch_in_progress"),
    ("completed", "retry_pending", "quota_switch_completed"),
    ("failed", "manual_required", "migration_failed"),
    ("cancelled", "manual_required", "migration_failed"),
])
def test_switch_state_follows_the_restart_keyed_by_the_quota_close(monkeypatch, status, state, reason):
    """额度关闭接单后，换号状态按以这次关闭为键的会话重启回执投影

    进行中显示正在切换，完成后等待排队消息执行，失败或取消要求手动选择；没有对应重启时继续显示额度阻塞。
    """
    monkeypatch.setattr(family_quota, "auto_migration_enabled", lambda record: True)
    gate = {"state": "closed", "reason": "quota_threshold"}
    record = {"resident_id": "resident_aaaaaaaaaaaa", "intake_transition_id": "quota:rejected:abc",
              "session_restart": {"request_id": "switch:quota:rejected:abc", "status": status}}
    projected = family_quota.quota_switch_state(record, execution_gate=gate)
    assert (projected["state"], projected["reason"]) == (state, reason)
    other = {**record, "session_restart": {"request_id": "switch:quota:older", "status": status}}
    assert family_quota.quota_switch_state(other, execution_gate=gate)["state"] == "account_blocked"
    manual = family_quota.quota_switch_state(record, execution_gate={"state": "closed", "reason": "manual"})
    assert (manual["state"], manual["reason"]) == ("unavailable", "manual")
    monkeypatch.setattr(family_quota, "auto_migration_enabled", lambda record: False)
    assert family_quota.quota_switch_state(record, execution_gate=gate)["reason"] == "auto_switch_disabled"


def test_unrelated_transition_is_left_alone(rejected):
    f = rejected
    record = _record(f.rid)
    input_queue_domain.commit_resident_intake_state(record, "closed")
    assert quota_rejection.recover(f.task["task_id"], f.task["payload"]) is None
    assert f.calls == []


def test_native_usage_after_rejection_wakes_original_queue_without_switching(rejected, monkeypatch):
    """真实拒绝后按原消息恢复，其他模型组仍耗尽不阻塞当前模型。"""
    from management_portal.society_service import lifecycle
    from management_portal.society_service.resident import execution_work
    from management_portal.execution.quota_reset_time import reset_epoch_seconds

    f = rejected
    record = _record(f.rid)
    record["backend"] = "antigravity"
    record["execution_settings"].update(model="gemini-4-neon-high", auto_switch_on_quota=False)
    records.save_resident_record(record, commit_configuration=True)
    f.task["payload"]["provider"] = "antigravity"
    rejected_at = reset_epoch_seconds(f.task["payload"]["rejected_at"])
    window = dict(quota_group="Gemini Models", remaining_percent=100, observed_at=rejected_at)
    f.accounts[:] = [dict(account_id="antigravity_one", backend_route_id="one", provider="antigravity",
                          status="ok", quota_reserve={}, rate_limits=[
                              window, dict(window, quota_group="Claude and GPT models", remaining_percent=0)])]
    wakes = []
    monkeypatch.setattr(lifecycle, "wake_execution_binding", wakes.append)
    def waiting():
        return [item["user_message_id"] for item in execution_work.read(_record(f.rid))["queue"]]
    original = waiting()
    assert original[0] == f.mid
    assert recover(f) == 60
    assert not wakes and _record(f.rid)["intake_open"] is False
    window["observed_at"] += 1
    assert recover(f) is None
    assert _record(f.rid)["intake_open"] is True
    assert recover(f) is None
    assert wakes == [f.rid] and not f.calls and waiting() == original
