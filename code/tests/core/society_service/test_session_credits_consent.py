"""Human consent stays with exactly the explicitly created target Session.

:module: platform.core
"""
from tests.support.session_credits_consent_test_support import paid_quota
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from tests.support.resident_quota_policy import put_quota_policy

from management_portal.execution.accounts import monitor as account_monitor
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.accounts.monitor import AccountMonitor
from management_portal.execution.accounts.quota import credits_available
from management_portal.society_service.resident import backend as resident_backend, domain as resident_domain, restart_domain as resident_restart_domain
from management_portal.society_service.resident import session_credits as resident_session_credits
from management_portal.society_service.domain_ports import execution_port
from tests.support.session_restart_test_support import _restart_domain, _bind
from tests.support.codex_quota_reserve_test_support import scheduler, submit, claim




@pytest.mark.parametrize("changes", [{"balance": 0}, {"balance": -1}, {"balance": float('nan')},
    {"has_credits": False}, {"authenticated": False}, {"stale": True},
    {"observed_at": 1}, {"observed_at": time.time() + 1000}])
def test_credit_consent_cannot_replace_real_usable_account_reading(changes):
    assert credits_available(paid_quota())
    assert not credits_available(paid_quota(**changes))


def test_credit_consent_neither_enables_account_nor_changes_default_policy(monkeypatch):
    monkeypatch.setattr(resident_session_credits, "human_actor", lambda _: True)
    consent = {"account_id": "one", "confirmed": True}
    account = {"account_id": "one", "quota_protection_enabled": True}
    with pytest.raises(ValueError, match="停用"):
        resident_session_credits.validate_target_consent(consent, "alice", {**account, "enabled": False}, "codex", "operation")
    assert resident_session_credits.validate_target_consent(consent, "alice", account, "codex", "operation") is True
    assert account == {"account_id": "one", "quota_protection_enabled": True}


@pytest.mark.parametrize("actor", ["resident_dbcd3920b7cc", "service-user"])
def test_nonhuman_cannot_grant_or_replay_human_consent(monkeypatch, actor):
    monkeypatch.setattr(resident_session_credits, "get_portal_access_store",
                        lambda: SimpleNamespace(is_service_actor=lambda value: value == "service-user"))
    with pytest.raises(PermissionError, match="人类"):
        resident_domain.restart_resident_session("resident_aaaaaaaaaaaa", actor,
                                                {"credits_consent": {"confirmed": True}})


@pytest.mark.parametrize("bad", [None, {}, {"account_id": "two", "confirmed": True},
    {"account_id": "one", "confirmed": "true"}, {"account_id": "one", "confirmed": True, "always": True}])
def test_confirmation_requires_explicit_matching_scope(monkeypatch, bad):
    monkeypatch.setattr(resident_session_credits, "human_actor", lambda _: True)
    account = {"account_id": "one", "quota_protection_enabled": True}
    with pytest.raises(ValueError):
        resident_session_credits.validate_target_consent(bad, "alice", account, "codex", "operation")
    with pytest.raises(ValueError):
        resident_session_credits.validate_target_consent({"account_id": "one", "confirmed": True}, "alice", account, "codex", "")


@pytest.mark.parametrize("strategy", ["preserve", "fresh"])
@pytest.mark.parametrize("scenario", ["bound", "unbound", "queued", "imported", "cancelling"])
def test_restart_cannot_grant_session_credits(monkeypatch, isolated_portal_case, strategy, scenario):
    from copy import deepcopy
    from management_portal.society_service.resident import execution_work as resident_execution_work

    with isolated_portal_case():
        record, operations, saved = _restart_domain(monkeypatch)
        if scenario in {"unbound", "queued", "imported"}:
            monkeypatch.setattr(resident_backend, "session_record", lambda *_args, **_kwargs: {})
        if scenario == "cancelling":
            record["session_restart"] = {"status": "cancelling"}
        if scenario == "imported":
            record["resident_id"] = "resident_bbbbbbbbbbbb"
        work = {"user_message_id": "msg_original", "status": "queued"} if scenario == "queued" else {}
        monkeypatch.setattr(resident_execution_work, "read", lambda *_: work)
        original = deepcopy((record, work))
        body = {"target_provider": "codex", "target_account": "one", "context_strategy": strategy,
                "idempotency_key": "paid-switch", "credits_consent": {"account_id": "one", "confirmed": True}}
        for _ in range(2):
            with pytest.raises(ValueError, match="首次真实输入" if strategy == "preserve" else "preserve"):
                resident_domain.restart_resident_session(record["resident_id"], "alice", body)
            assert (record, work) == original and not saved and not operations


def test_scheduler_preparation_consent_is_exact_account_and_execution(scheduler, put_quota_policy):
    account = scheduler.accounts.get("one").account_id
    scheduler.update_account_quota(account, paid_quota())
    scheduler.update_account_quota("two", paid_quota())
    binding = "session-restart:paid-scope"
    wrong = submit(scheduler, account="two", binding_id=binding)
    other = submit(scheduler, binding_id=binding)
    intended = submit(scheduler, binding_id=binding, operation="create")
    from management_portal.execution.accounts.session_credits import override_allows
    put_quota_policy({"binding_id": binding, "enabled": True, "revision": 1,
        "credits_scope": {"account_id": account, "operation_id": "paid-create", "execution_id": intended.execution_id}})
    with scheduler.changes.connect() as connection:
        _, policies = scheduler.quota.quota_states(connection, {"codex:one", "codex:two"}, {binding}, now=time.time())
    assert not override_allows(policies, binding, scheduler.accounts.get("two").account_id, intended.execution_id)
    assert not override_allows(policies, binding, account, other.execution_id)
    assert override_allows(policies, binding, account, intended.execution_id)
    for request in (wrong, other, intended):
        assert scheduler.snapshot(request.execution_id)["scheduler"]["queue_reason"] == "ready"
    assert claim(scheduler)["execution"]["execution_id"] == wrong.execution_id


def test_scheduler_session_consent_is_not_inherited_on_rebind_reset_or_fork(scheduler, put_quota_policy):
    account = scheduler.accounts.get("one").account_id
    scheduler.update_account_quota(account, paid_quota())
    binding = "resident:resident_010101010101"
    store = AgentDataStore()
    _bind(store, binding, "codex", "paid-thread", backend_route_id="one")
    ref = store.provider_binding(binding)["provider_session_ref"]
    put_quota_policy({"binding_id": binding, "enabled": True, "revision": 1,
        "credits_scope": {"account_id": account, "operation_id": "paid-create", "provider_session_ref": ref}})
    states = scheduler.binding_quota_states({binding: account, "resident:fork-child": account})
    assert all(state["state"] == "open" for state in states.values())
    assert states[binding]["override_enabled"]
    assert not states["resident:fork-child"]["override_enabled"]
    assert scheduler.binding_quota_states({binding: scheduler.accounts.get("two").account_id})[binding]["override_enabled"] is False
    _bind(store, "session-restart:replacement", "codex", "next-thread", backend_route_id="one")
    store.replace_provider_binding(binding, "session-restart:replacement")
    assert scheduler.binding_quota_states({binding: account})[binding]["override_enabled"] is False
    store.delete_provider_binding(binding)
    assert scheduler.binding_quota_states({binding: account})[binding]["override_enabled"] is False


def test_credit_exhaustion_and_failed_refresh_close_scoped_override(scheduler, put_quota_policy):
    account = scheduler.accounts.get("one").account_id
    scheduler.update_account_quota(account, paid_quota())
    binding = "resident:resident_020202020202"
    store = AgentDataStore(); _bind(store, binding, "codex", "credit-thread", backend_route_id="one")
    put_quota_policy({"binding_id": binding, "enabled": True, "revision": 1,
        "credits_scope": {"account_id": account, "operation_id": "paid-create",
                          "provider_session_ref": store.provider_binding(binding)["provider_session_ref"]}})
    assert scheduler.binding_quota_states({binding: account})[binding]["override_enabled"] is True
    scheduler.update_account_quota(account, paid_quota(balance=0))
    assert scheduler.binding_quota_states({binding: account})[binding]["override_enabled"] is False
    scheduler.update_account_quota(account, paid_quota())
    scheduler.update_account_quota(account, {"status": "unknown", "credits": {}})
    assert scheduler.binding_quota_states({binding: account})[binding]["override_enabled"] is False


def test_monitor_publishes_authenticated_credit_readings_and_revokes_on_failure(monkeypatch, scheduler):
    account = scheduler.accounts.get("one")
    clock = Mock(return_value=time.time())
    monkeypatch.setattr(account_monitor, "time", SimpleNamespace(time=clock))
    read = Mock(return_value={"rateLimits": {
        "primary": {"usedPercent": 100, "windowDurationMins": 300},
        "credits": {"hasCredits": True, "balance": "10"},
    }})
    monkeypatch.setattr('management_portal.execution.providers.codex_app_server_client.client_for_socket',
                        lambda _: SimpleNamespace(request=read))
    monkeypatch.setattr(scheduler.accounts, "runtime_catalog", lambda *_: {})
    monitor = AccountMonitor(scheduler.accounts, scheduler)
    monkeypatch.setattr(monitor, "refresh_usage", lambda *_: None)
    monitor.refresh_account(account)
    quota = scheduler.health()["capacity_partitions"][account.capacity_key]["quota_reserve"]
    assert quota["credits"]["authenticated"] is True
    assert credits_available(quota)
    read.side_effect = TimeoutError()
    monitor.refresh_account(account)
    assert read.call_count == 1
    clock.return_value += account_monitor.MIN_READ_INTERVAL_SECONDS + 1
    monitor.refresh_account(account)
    quota = scheduler.health()["capacity_partitions"][account.capacity_key]["quota_reserve"]
    assert read.call_count == 2 and quota["credits"] == {}
    assert not credits_available(quota)


def test_family_cannot_copy_session_consent_and_supervision_uses_scheduler(monkeypatch):
    from management_portal.society_service.family import role_intake as family_quota; from management_portal.society_service.resident import record_domain as resident_record_domain
    facade = {"resident_id": "resident_aaaaaaaaaaaa", "quota_reserve_override": {
        "binding_id": "resident:resident_aaaaaaaaaaaa", "enabled": True, "revision": 1,
        "credits_scope": {"account_id": "codex_one", "operation_id": "one",
                          "provider_session_ref": "specific_session"}}}
    role = {"resident_id": "resident_bbbbbbbbbbbb"}
    monkeypatch.setattr(resident_record_domain, "state_lock", lambda *_: pytest.fail("must not propagate consent"))
    monkeypatch.setattr(family_quota.roster, "is_operating_role", lambda _: True)
    monkeypatch.setattr(family_quota, "_facade_of", lambda _: facade)
    assert family_quota._restore_role_intake(role) == role
    assert "quota_reserve_override" not in role
    for allowed in (False, True):
        monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(binding_quota_states=lambda values: {
            binding: {"override_enabled": allowed} for binding in values}))
        assert resident_session_credits.override_enabled(facade) is allowed


def test_paid_execution_still_stops_when_credits_run_out(scheduler, put_quota_policy):
    account = scheduler.accounts.get("one").account_id
    scheduler.update_account_quota(account, paid_quota())
    request = submit(scheduler, binding_id="session-restart:paid-running", operation="create")
    put_quota_policy({"binding_id": request.session.binding_id, "enabled": True, "revision": 1,
        "credits_scope": {"account_id": account, "operation_id": "paid-create", "execution_id": request.execution_id}})
    assert claim(scheduler)["execution"]["execution_id"] == request.execution_id
    assert not scheduler.snapshot(request.execution_id)["scheduler"]["cancel_requested"]
    scheduler.update_account_quota(account, paid_quota(balance=0))
    assert not scheduler.binding_quota_states({request.session.binding_id: account})[request.session.binding_id]["override_enabled"]
    assert not scheduler.snapshot(request.execution_id)["scheduler"]["cancel_requested"]


def test_completed_restart_finishes_without_another_submission(monkeypatch):
    from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain

    state = {"restart_id": "legacy-paid", "status": "completed", "credits_authorization": {"account_id": "one"}}
    step = {"resident_id": "resident_aaaaaaaaaaaa", "state": state, "prepared_binding_id": "session-restart:old"}
    monkeypatch.setattr(resident_record_domain, "find_resident", lambda _: {"session_restart": state})
    monkeypatch.setattr(execution_port, "service", lambda: pytest.fail("completed session must not be submitted again"))
    discarded = []
    monkeypatch.setattr(resident_backend, "discard_prepared_session", discarded.append)
    resident_restart_domain.resume_resident_session_restart(step)
    assert discarded == [step["prepared_binding_id"]]
