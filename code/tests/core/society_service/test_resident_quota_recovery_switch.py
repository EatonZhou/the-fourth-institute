"""The explicit quota policy also governs bounded failed-input recovery.

:module: resident.session
:importance: P1
:aspects: functional, behavior
"""

from tests.support.cross_owner_storage_test_support import owners  # noqa: F401 - fixture dependencies
from tests.support.team_workflow_test_support import team  # noqa: F401 - fixture dependencies
from tests.support.resident_quota_recovery_switch_test_support import exhausted
from types import SimpleNamespace


from management_portal.society_service.family import role_intake as family_quota; from management_portal.society_service.resident import record_domain as records, restart_domain as restart, work_recovery as recovery
from management_portal.society_service.domain_ports import execution_port
from tests.support.cross_owner_storage_test_support import ACTOR
from tests.support.resident_mailbox_requeue_test_support import _record
from tests.support.resident_work_recovery_test_support import _account




def test_explicit_disabled_never_migrates_even_when_legacy_selection_is_auto(exhausted):
    f = exhausted
    record = _record(f.rid)
    record["execution_settings"].update(account_selection="auto", auto_switch_on_quota=False)
    records.save_resident_record(record, commit_configuration=True)
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    assert f.calls == []


def test_failed_work_with_no_match_or_fallback_projects_manual(exhausted):
    f = exhausted
    f.order.clear()
    f.accounts[1]["enabled"] = False
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    projected = family_quota.quota_switch_state(_record(f.rid), execution_gate={"state": "closed", "reason": "quota_used_up"})
    assert projected["reason"] == "default_backends_unavailable"
    assert projected["message"] == family_quota.NO_DEFAULT_BACKEND
    assert f.calls == []


def test_failed_work_keeps_model_before_configured_backend(exhausted):
    f = exhausted
    f.order[:] = ["claude:subscription_login"]
    f.accounts.append(_account("claude", "other", 95))
    f.accounts[1]["selection_catalog"].update(default_model="other", models=["other", "default"])
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    payload, = f.calls
    assert (payload["target_account"], payload["model"]) == ("two", "default")


def test_failed_work_does_not_skip_later_default_candidates_after_two_switches(exhausted):
    f = exhausted
    f.accounts.extend([_account("codex", "three", 90), _account("codex", "four", 60)])
    record = _record(f.rid)
    recovery.set_recovery_entry(record, f.mid, switch_attempts=2, tried_accounts=["codex_two", "codex_three"])
    records.save_resident_record(record)
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    payload, = f.calls
    assert payload["target_account"] == "four"
    assert restart._requested_restart(payload) == ("switch_account", "preserve")
    assert recovery.recovery_entry(_record(f.rid), f.mid)["pending_restart"] == payload
    assert payload["idempotency_key"] == f"work-recovery:{f.mid}:3"
    assert recovery.recovery_entry(_record(f.rid), f.mid).get("attempts", 0) == 0  # no business replay here


def test_context_rejection_stops_retry_and_exposes_manual_reason(exhausted, monkeypatch):
    f = exhausted
    def reject(*args, **kwargs):
        f.calls.append(args[2])
        raise ValueError("context preservation unavailable")
    monkeypatch.setattr(restart, "restart_resident_session", reject)
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    record = _record(f.rid)
    assert recovery.recovery_entry(record, f.mid)["switch_reason"] == "migration_failed"
    projected = family_quota.quota_switch_state(record, execution_gate={"state": "closed", "reason": "quota_used_up"})
    assert projected["state"] == "manual_required" and projected["reason"] == "migration_failed"
    recovery.set_recovery_entry(record, f.mid, checked_at=0)
    records.save_resident_record(record)
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    assert len(f.calls) == 1
    assert _record(f.rid)["backend_route_id"] == "one"


def test_switch_off_during_selection_prevents_migration(exhausted, monkeypatch):
    f = exhausted
    def accounts():
        record = _record(f.rid)
        record["execution_settings"]["auto_switch_on_quota"] = False
        records.save_resident_record(record, commit_configuration=True)
        return {"accounts": f.accounts}
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=accounts))
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    assert f.calls == []


def test_previous_failed_input_does_not_override_new_message_switch_state(exhausted, monkeypatch):
    f = exhausted
    record = _record(f.rid)
    recovery.set_recovery_entry(record, f.mid, switch_reason="migration_failed")
    records.save_resident_record(record)
    from management_portal.society_service.resident import execution_work as resident_execution_work
    monkeypatch.setattr(resident_execution_work, "read", lambda _: {"user_message_id": "msg_new_input"})
    monkeypatch.setattr(resident_execution_work, "is_active", lambda _: True)
    projection = family_quota.quota_switch_state(record, execution_gate={"state": "closed", "reason": "quota_used_up"})
    assert projection["state"] == "ready" and projection["reason"] == ""


def test_bounded_recovery_exhaustion_is_manual_not_an_infinite_retry(exhausted):
    f = exhausted
    record = _record(f.rid)
    recovery.set_recovery_entry(record, f.mid, attempts=2)
    records.save_resident_record(record)
    projection = family_quota.quota_switch_state(record, execution_gate={"state": "closed", "reason": "quota_used_up"})
    assert projection["state"] == "manual_required" and projection["reason"] == "migration_failed"
    assert recovery.reconcile_failed_work([record]) == 0
    assert not f.calls

def test_unadmitted_legacy_failure_retries_only_after_confirmation(exhausted):
    f = exhausted
    record = _record(f.rid)
    recovery.set_recovery_entry(record, f.mid, switch_reason="migration_failed",
                                switch_attempts=1, tried_accounts=["codex_two"])
    records.save_resident_record(record)
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    payload, = f.calls
    assert restart._requested_restart(payload) == ("switch_account", "preserve")
    gate = {"state": "open"}
    assert family_quota.quota_switch_state(_record(f.rid), execution_gate=gate)["state"] == "switching"
    assert payload["target_account"] == "two"
    record = _record(f.rid)
    assert recovery.latest_failed_input(record)["message_id"] == f.mid
    record["session_restart"] = {"request_id": payload["idempotency_key"], "status": "completed"}
    record["backend_route_id"] = "two"
    recovery.set_recovery_entry(record, f.mid, checked_at=0)
    records.save_resident_record(record, commit_configuration=True)

    assert family_quota.quota_switch_state(_record(f.rid), execution_gate=gate)["state"] == "retry_pending"
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 1
    assert family_quota.quota_switch_state(_record(f.rid), execution_gate=gate)["state"] == "ready"
    entry = recovery.recovery_entry(_record(f.rid), f.mid)
    assert entry["attempts"] == 1 and entry["pending_restart"] is None
    assert recovery.reconcile_failed_work([_record(f.rid)]) == 0
    assert f.calls == [payload]
