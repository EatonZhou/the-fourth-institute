"""Default account policy: quota, compatibility, pinning and safe recovery.

:module: platform.core
"""
from tests.support.account_selection_test_support import account, api_account
from copy import deepcopy
import pytest

from management_portal.execution.accounts.selection import candidates
from management_portal.society_service.resident import default_backend as defaults
from management_portal.society_service.resident.account_policy import fallback_account, migration_target_options






@pytest.mark.parametrize("provider", ["codex", "claude", "kimi", "dsh", "opencode"])
def test_configured_api_without_balance_is_usable_for_selection_and_recovery(provider):
    from management_portal.society_service.resident.account_policy import account_available
    row = api_account(provider=provider)
    before = deepcopy(row)
    assert candidates([row], row, model="model", effort="high") == [row]
    assert account_available(row)
    assert row["quota_reserve"]["remaining"] is None
    assert row == before  # Unknown balance must stay unknown.


@pytest.mark.parametrize("remaining", [None, 0, -1, float("nan")])
def test_first_admission_uses_the_default_api_without_a_balance_endpoint(monkeypatch, remaining):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    row = api_account()
    row["quota_reserve"].update(remaining=remaining, fresh=True)
    registration = {"account_id": row["account_id"], "route_id": row["backend_route_id"],
                    "provider": row["provider"], "kind": row["kind"], "enabled": True,
                    "config": {"api_id": row["billing_account_id"]}}
    monkeypatch.setattr(account_registrations, "registrations", lambda provider=None: [registration])
    monkeypatch.setattr(account_selection, "observations", lambda: [row])
    record = {"backend": "codex", "backend_route_id": row["backend_route_id"],
              "execution_settings": {"account_selection": "auto", "model": "model", "reasoning_effort": "high"}}
    result = defaults.configuration(record, {})
    assert result["backend_route_id"] == row["backend_route_id"]
    assert result["runtime_settings"]["account_selection"] == "auto"
    assert result["runtime_settings"]["model"] == "model"


@pytest.mark.parametrize("change", [
    {"enabled": False},
    {"selection_catalog": {"fresh": True, "models": ["other"]}},
])
def test_unmeasured_api_still_respects_account_and_model_readiness(change):
    row = api_account()
    row.update(change)
    assert candidates([row], row, model="model", effort="high") == []


@pytest.mark.parametrize("balance", [
    {"status": "not_supported"},
    {"status": "unavailable"},
    {"status": "ok", "metric_kind": "availability", "is_available": True},
])
def test_optional_balance_reading_does_not_gate_the_configured_api(balance):
    row = api_account()
    row["balance"] = balance
    assert candidates([row], row, model="model") == [row]


@pytest.mark.parametrize("catalog", [{}, {"fresh": False, "models": ["old-model"]}])
@pytest.mark.parametrize("login_state", ["unknown", "loading", None])
def test_startup_does_not_wait_for_optional_monitor_observations(catalog, login_state):
    row = account("one")
    row.update(selection_catalog=catalog, login_state=login_state, status="loading", quota_reserve={})
    assert candidates([row], row, model="new-model", effort="high") == [row]


def test_first_admission_without_catalog_uses_provider_default(monkeypatch):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    row = account("one")
    row.update(selection_catalog={}, login_state="unknown", quota_reserve={"automatic_paused": True, "fresh": False})
    registration = {**row, "route_id": "one"}
    monkeypatch.setattr(account_selection, "observations", lambda: [row])
    monkeypatch.setattr(account_registrations, "registrations", lambda provider=None: [registration])
    record = {"backend": "codex", "backend_route_id": "one",
              "execution_settings": {"account_selection": "auto"}}
    chosen = defaults.configuration(record, {})
    assert chosen["backend_route_id"] == "one"
    assert chosen["runtime_settings"]["model"] == ""


@pytest.mark.parametrize("remaining", [None, 0, -1, float("nan")])
@pytest.mark.parametrize("fresh", [False, True])
def test_disabled_balance_protection_never_requires_positive_balance(remaining, fresh):
    row = api_account()
    row["quota_reserve"].update(remaining=remaining, fresh=fresh)
    assert candidates([row], row, model="model") == [row]


def test_account_selection_ignores_balance_threshold():
    from management_portal.execution.accounts.quota import quota_state
    row = api_account()
    row["quota_reserve"] = quota_state(
        {"remaining_balance": 0, "observed_at": 100, "complete": True}, now=100,
        threshold={"metric": "balance", "unit": "USD", "value": 1, "supported": True},
    )
    assert candidates([row], row) == [row]
    row["quota_reserve"] = quota_state(
        {"remaining_balance": 0, "observed_at": 100}, now=100,
        threshold={"metric": "balance", "unit": "USD", "value": 0, "supported": True},
    )
    assert candidates([row], row) == [row]


def test_unmeasured_api_preserves_billing_scope_and_requires_explicit_selection(monkeypatch):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    from management_portal.execution.accounts.accounts import DefaultAccountUnavailable
    row = api_account()
    other_api = api_account("other", api_id="other-api")
    other_harness = api_account("other-harness", provider="kimi")
    missing_scope = api_account("missing", api_id="")
    assert candidates([other_api, other_harness, missing_scope], row) == []
    assert candidates([missing_scope], missing_scope) == []
    monkeypatch.setattr(account_registrations, "registrations", lambda provider: [
        {"account_id": row["account_id"], "route_id": row["backend_route_id"],
         "provider": "codex", "kind": "api_profile", "config": {"api_id": "custom-api"}}])
    for anchor in ("", "removed"):
        with pytest.raises(DefaultAccountUnavailable):
            account_selection.select("codex", anchor=anchor, accounts=[row])


def test_api_ranking_handles_unknown_balances_without_inventing_headroom():
    unknown, measured = api_account("unknown"), api_account("measured")
    measured["quota_reserve"].update(fresh=True, remaining=80)
    assert candidates([unknown, measured], unknown) == [measured, unknown]
    assert candidates([unknown, measured], unknown, current="unknown")[0] == unknown
    measured["active_count"] = 2
    assert candidates([measured, unknown], unknown)[0] == unknown


@pytest.mark.parametrize("change", [
    {"enabled": False}, {"login_state": "login_expired"},
    {"selection_catalog": {"fresh": True, "models": ["other"]}},
    {"provider": "claude"}, {"kind": "api_profile", "billing_account_id": "paid"},
])
def test_automatic_excludes_unavailable_and_incompatible_accounts(change):
    source, bad, good = account("source", 0), account("bad", 100), account("good")
    bad.update(change)
    assert candidates([bad, good], source, model="model", effort="high") == [good]


def test_capacity_then_stable_id_and_bound_session_stability():
    busy, free, fuller = account("busy", 100), account("free", 60), account("fuller", 80)
    busy["active_count"] = 2
    assert candidates([busy, free, fuller], busy)[0] == free
    assert candidates([busy, free, fuller], busy, current="free")[0] == free
    assert candidates([free, fuller], busy, effort="unsupported", model="model") == []


def test_recovery_uses_same_candidates_and_never_implicit_cross_backend():
    source, depleted, good = account("source", 0), account("depleted", 0), account("good")
    other = account("other"); other["provider"] = "claude"
    assert fallback_account([source, depleted, other], "codex", "source", []) == {}
    assert fallback_account([source, good, other], "codex", "source", [], model="model") == good
    assert migration_target_options(good, "codex", source_settings={"model": "model", "reasoning_effort": "high"})["context_strategy"] == "preserve"


def test_fixed_and_bound_sessions_do_not_reselect(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A pinned session must not query another account")
    monkeypatch.setattr("management_portal.execution.accounts.selection.observations", unexpected)
    record = {"backend": "codex", "backend_route_id": "one", "execution_settings": {"account_selection": "fixed"}}
    assert defaults.configuration(record, {}) is None
    record["execution_settings"]["account_selection"] = "auto"
    assert defaults.configuration(record, {"backend_route_id": "one", "backend_session_id": "thread"}) is None


def test_auto_selection_preserves_missing_configured_scope(monkeypatch):
    from management_portal.execution.accounts import registrations, selection
    from management_portal.execution.accounts.types import DefaultAccountUnavailable

    # The saved route is gone. A matching account ID on a different route
    # does not restore that scope, even if a subscription is available.
    other = account("retired")
    other["backend_route_id"] = "another"
    monkeypatch.setattr(registrations, "registrations", lambda _: [{**other, "route_id": "another"}])
    monkeypatch.setattr(selection, "observations", lambda: [other])
    record = {"backend": "codex", "backend_route_id": "retired",
              "execution_settings": {"account_selection": "auto"}}
    with pytest.raises(DefaultAccountUnavailable, match="scope"):
        defaults.configuration(record, {})


def test_auto_selection_uses_one_registration_snapshot_and_exact_account_id(monkeypatch):
    from management_portal.execution.accounts import registrations, selection

    source = api_account("source")
    source["backend_route_id"] = "paid"
    other = account("other")
    other["backend_route_id"] = "source"
    reads = []

    def registered(provider):
        reads.append(provider)
        return [{**row, "route_id": row["backend_route_id"]} for row in (other, source)]

    monkeypatch.setattr(registrations, "registrations", registered)
    monkeypatch.setattr(selection, "observations", lambda: [other, source])
    record = {"backend": "codex", "backend_route_id": "paid",
              "execution_settings": {"account_selection": "auto", "model": "model"}}
    assert defaults.configuration(record, {})["backend_route_id"] == "paid"
    assert reads == ["codex"]


@pytest.mark.parametrize("change", [
    {"kind": "subscription_login", "config": {}},
    {"config": {"api_id": "different-billing"}},
    {"route_id": "changed-route"},
])
def test_auto_selection_skips_observations_for_a_replaced_registration(change):
    from management_portal.execution.accounts.selection import select
    from management_portal.execution.accounts.types import DefaultAccountUnavailable

    source = api_account("source")
    stale = api_account("first")
    rows = [{"account_id": item["account_id"], "route_id": item["backend_route_id"],
             "provider": "codex", "kind": "api_profile", "config": {"api_id": item["billing_account_id"]}}
            for item in (source, stale)]
    rows[1].update(change)
    with pytest.raises(DefaultAccountUnavailable):
        select("codex", anchor="source", accounts=[stale], registered_accounts=rows)
    selected = select("codex", anchor="source", accounts=[stale, source], registered_accounts=rows)
    assert selected == rows[0]


def test_explicit_backend_auto_does_not_inherit_site_backend_order(monkeypatch):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    source = account("gemini")
    source.update(provider="antigravity")
    source["selection_catalog"].update(models=["gemini-flash"], default_model="gemini-flash")
    codex = account("seven")
    codex["selection_catalog"].update(default_model="codex-model", models=["codex-model"])
    monkeypatch.setattr(account_selection, "observations", lambda: [codex, source])
    monkeypatch.setattr(account_registrations, "registrations", lambda provider=None: [
        {**row, "route_id": row["backend_route_id"]} for row in [source, codex]
        if provider is None or provider == row["provider"]])
    record = {"backend": "antigravity", "backend_route_id": "gemini",
              "execution_settings": {"model": "gemini-flash", "account_selection": "auto"}}
    result = defaults.configuration(record, {})
    assert result["backend"] == "antigravity"
    assert result["backend_route_id"] == "gemini"
    assert result["runtime_settings"]["model"] == "gemini-flash"
    del record["execution_settings"]["model"]
    result = defaults.configuration(record, {})
    assert result["backend_route_id"] == "gemini"
    assert result["runtime_settings"]["model"] == ""


def test_first_admission_preserves_configured_model(monkeypatch):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    rows = [{"account_id": n, "provider": "codex", "kind": "subscription_login", "route_id": n} for n in ("one", "two")]
    monkeypatch.setattr(account_registrations, "registrations", lambda provider=None: rows)
    monkeypatch.setattr(account_selection, "observations", lambda: [account("one", 0), account("two")])
    record = {"backend": "codex", "backend_route_id": "one", "execution_settings": {"model": "model", "account_selection": "auto"}}
    before = deepcopy(record)
    result = defaults.configuration(record, {})
    assert result["backend_route_id"] == "one"
    assert result["runtime_settings"]["model"] == "model" and record == before


def test_preparation_uses_saved_binding_before_account_selection():
    from types import SimpleNamespace
    from management_portal.execution.service import ExecutionPreparation
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from unittest.mock import Mock
    accounts, manager = Mock(), Mock()
    manager.prepare.return_value = SimpleNamespace(backend_route_id="saved", backend_session_id="native")
    accounts.resolve.return_value = SimpleNamespace(route_id="saved")
    request = ExecutionRequest.new(actor="test", prompt="hello", provider="codex", service_type="agent_session",
        operation="turn", session=SessionOptions(mode="persistent", binding_id="resident:test"))
    result = ExecutionPreparation(accounts=accounts, session_manager=manager).prepare(request)
    accounts.resolve.assert_called_once_with("codex", "saved", request.runtime_options, bound=True)
    assert result.session.backend_route_id == "saved"


def test_automatic_respects_api_billing_scope_independently_of_close_threshold():
    source, other = account("source"), account("other")
    other["quota_reserve"]["status"] = "reserved"
    assert candidates([other], source) == [other]
    for row, billing in [(source, "first"), (other, "second")]:
        row.update(kind="api_profile", billing_account_id=billing)
        row["quota_reserve"]["status"] = "available"
    assert candidates([other], source) == []


def test_selection_setting_round_trips_and_validates():
    from management_portal.society_service.resident.runtime_payload import runtime_settings_updates_from_payload
    from management_portal.execution.resident.runtime_settings import normalize_settings
    for value in ["auto", "fixed"]:
        assert normalize_settings(runtime_settings_updates_from_payload({"account_selection": value}))["account_selection"] == value
    with pytest.raises(ValueError):
        runtime_settings_updates_from_payload({"account_selection": "random"})


def test_no_candidate_or_missing_scope_never_uses_unrelated_api(monkeypatch):
    from management_portal.execution.accounts import selection as account_selection, registrations as account_registrations
    from management_portal.execution.accounts.accounts import DefaultAccountUnavailable
    monkeypatch.setattr(account_registrations, "registrations", lambda provider: [
        {"account_id": "known", "route_id": "known", "provider": "codex", "kind": "subscription_login"}])
    for anchor in ("known", "deleted"):
        with pytest.raises(DefaultAccountUnavailable):
            account_selection.select("codex", anchor=anchor, accounts=[{**account("known", 0), "enabled": False}])


def test_backend_priority_drives_quota_recovery():
    from management_portal.society_service.family import role_intake as family_quota
    source, fuller, claude = account("one", 10), account("two", 80), account("claude", 50)
    claude.update(provider="claude", selection_catalog={"fresh": True, "default_model": "sonnet", "models": ["sonnet"]})
    for a in [source, fuller]:
        a["selection_catalog"]["default_model"] = "model"
    samples = [source, fuller, claude]
    order = ["claude:subscription_login", "codex:subscription_login"]
    record = {"backend": "codex", "backend_route_id": "one", "execution_settings": {"model": "model", "account_selection": "auto"}}
    assert family_quota.auto_migration_priority(record) == []
    models = [{"kind": order[0], "model": "sonnet"}]
    record["execution_settings"].update(auto_switch_on_quota=True, emergency_switch_on_quota=True, quota_model_order=models)
    assert family_quota.auto_migration_priority(record) == models
    # Existing sessions keep same-kind preference before crossing to the sorted fallback.
    assert fallback_account(samples, "codex", "one", [], priority=models, model="model") == fuller
    fuller["quota_reserve"]["remaining"] = 0
    fuller["quota_reserve"]["used_up"] = True
    assert fallback_account(samples, "codex", "one", [], priority=models, model="model") == dict(claude, migration_model="sonnet")
    assert fallback_account(samples, "codex", "one", ["two"], priority=models, model="model") == dict(claude, migration_model="sonnet")


def test_migration_checks_only_viable_targets_and_keeps_denied_accounts_out(monkeypatch):
    from management_portal.execution.accounts import backends

    source, tried, depleted, good = account("source"), account("tried"), account("depleted", 0), account("good")
    seen = []

    def deny(owner, candidates):
        seen.append((owner, candidates))
        return []

    monkeypatch.setattr(backends, "usable", deny)
    args = [source, tried, depleted]
    assert not fallback_account(args, "codex", "source", ["tried"], principal="owner", model="model")
    assert not seen
    assert not fallback_account([*args, good], "codex", "source", ["tried"], principal="owner", model="model")
    assert seen == [("owner", [good])]
