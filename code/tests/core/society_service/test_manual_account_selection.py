"""Explicit account selection must not spend target quota to save a choice.

:module: platform.core
"""
import pytest
from types import SimpleNamespace

from management_portal.society_service.resident import backend as resident_backend, restart_domain as resident_restart_domain
from management_portal.society_service.domain_ports import execution_port
from tests.support.session_restart_test_support import _restart_domain


def test_automatic_catalog_and_restart_share_resident_subscription_scope(monkeypatch):
    from management_portal.execution.accounts import backends, registrations, selection
    from management_portal.execution.accounts.types import DefaultAccountUnavailable
    from management_portal.society_service.resident import automatic_models
    from tests.support.account_selection_test_support import account, api_account

    rows = [account("five"), account("three"), account("other"), account("private"),
            account("empty", remaining=0), account("expired"), account("disabled"), api_account()]
    rows[1]["active_count"] = 1
    rows[5]["login_state"] = "login_expired"
    catalogs = {
        "five": {"models": ["luna"], "default_model": "luna"},
        "three": {"models": ["astra", "luna"], "default_model": "astra",
                  "efforts_by_model": {"astra": ["high"]}, "service_tiers_by_model": {"astra": ["fast"]}},
        "other": {"models": ["sol", "astra"], "default_model": "sol",
                  "efforts_by_model": {"astra": ["low"]}},
    }
    for row in rows:
        key = row["account_id"]
        row["selection_catalog"] = {"fresh": True, **catalogs.get(key, {"models": ["secret"]})}
    registered = [dict(r, route_id=r["backend_route_id"], enabled=r["account_id"] != "disabled") for r in rows]
    monkeypatch.setattr(registrations, "registrations", lambda provider: registered)
    monkeypatch.setattr(selection, "observations", lambda: rows)
    denied = {"private"}
    def usable(principal, samples):
        assert principal == "resident_test"
        return [a for a in samples if a["account_id"] not in denied]
    monkeypatch.setattr(backends, "usable", usable)
    def read(backend, account_id):
        assert backend == "codex"
        return dict(catalogs[account_id], account_id=account_id)
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(runtime_catalog=read))
    catalog = automatic_models.catalog("resident_test", "codex")
    assert sorted(catalog["models"]) == ["astra", "luna", "sol"]
    assert set(catalog["efforts_by_model"]["astra"]) == {"high", "low"}
    assert catalog["service_tiers_by_model"]["astra"] == ["fast"]
    request = {"model": "astra", "reasoning_effort": "high", "account_selection": "auto"}
    monkeypatch.setattr(resident_restart_domain, "resolve_account_configuration",
                        lambda provider, route: {"backend_route_id": route})
    target = resident_restart_domain._restart_target(request, {"account_id": "old"}, "antigravity", "codex",
                                                     resident_id="resident_test")
    assert target.route == "three"
    denied.add("three")
    with pytest.raises(DefaultAccountUnavailable):
        automatic_models.route("resident_test", "codex", request)


def test_automatic_catalog_without_monitor_models_uses_native_account(monkeypatch):
    from management_portal.society_service.resident import automatic_models

    monkeypatch.setattr(automatic_models, "_choices", lambda *a, **kw: [({}, {"route_id": "one"})])
    monkeypatch.setattr(automatic_models, "_read", lambda *a: {
        "models": ["helium"], "model_labels": {"helium": "Helium"}, "default_model": "helium"})
    assert automatic_models.catalog("resident_test", "antigravity")["model_labels"] == {"helium": "Helium"}
    assert automatic_models.route("resident_test", "antigravity", {"model": "helium"}) == "one"


@pytest.mark.parametrize('strategy', ['compact', 'visible'])
def test_manual_handoff_selects_target_without_model_or_quota(monkeypatch, strategy):
    record, operations, saved = _restart_domain(monkeypatch)
    detached = []
    monkeypatch.setattr(resident_backend, 'delete_session_identity', lambda *a, **kw: detached.append(kw))
    monkeypatch.setattr(execution_port, 'health', lambda: pytest.fail('Selection must not inspect target quota'))
    with pytest.raises(ValueError, match="preserve"):
        resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
            'target_account': 'one', 'context_strategy': strategy,
        })
    assert not operations and not detached and not saved


def test_manual_handoff_save_failure_restores_previous_binding(monkeypatch):
    from management_portal.society_service.resident import record_domain as resident_record_domain
    record, operations, _ = _restart_domain(monkeypatch)
    restored = []
    monkeypatch.setattr(resident_backend, 'delete_session_identity', lambda *a, **kw: None)
    monkeypatch.setattr(resident_backend, 'restore_replaced_session', lambda *a: restored.append(a))
    def fail_save(*a, **kw):
        raise RuntimeError('configuration save failed')
    monkeypatch.setattr(resident_record_domain, 'save_resident_record', fail_save)
    with pytest.raises(RuntimeError, match='configuration save failed'):
        resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
            'target_account': 'one', 'context_strategy': 'preserve',
        })
    assert len(restored) == 1 and not operations
    assert restored[0][1]['previous_binding']['backend_session_id'] == 'session_old'
    assert record.get('backend_route_id', 'zero') == 'zero'
    assert not record.get('session_restart')


def test_manual_native_preparation_bypasses_quota_only_for_candidate(monkeypatch):
    record, operations, _ = _restart_domain(monkeypatch)
    result = resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
        'target_account': 'one', 'context_strategy': 'preserve',
    })
    assert result['status'] == 'completed' and result['configuration_only']
    assert result['context_result'] == 'pending_first_input'
    assert record['backend_route_id'] == 'one'
    assert record['session_state'] == 'pending_create'
    assert not operations and not result['model_operation']
    assert not record.get('quota_reserve_override')


@pytest.mark.parametrize("body", [
    {}, {"operation": "switch_account", "target_provider": "codex"},
    {"operation": "switch_account", "account_selection": "fixed"},
])
def test_unassigned_restart_requires_a_choice_before_resolving_accounts(monkeypatch, body):
    from management_portal.execution.accounts.types import AccountChoiceRequired
    from management_portal.society_service.resident.quota_account_routes import _resident_quota_account_resolver

    record, operations, saved = _restart_domain(monkeypatch, source_route="", with_history=False)
    monkeypatch.setattr(resident_backend, "session_record", lambda *_args, **_kwargs: {})
    accounts = [{"account_id": "codex_one", "provider": "codex", "backend_route_id": "one"}]
    assert _resident_quota_account_resolver(accounts)(record, {}) == ""
    # First execution may auto-bind, but explicit restart still needs a target.
    with pytest.raises(AccountChoiceRequired):
        resident_restart_domain.restart_resident_session(record["resident_id"], "alice", body)
    assert not operations and not saved


def test_restart_inherits_the_native_empty_service_route(monkeypatch):
    from management_portal.execution.accounts import selection

    monkeypatch.setattr(selection, "select", lambda *_a, **_kw: pytest.fail("bound service must not reselect"))
    source = resident_restart_domain._session_restart_source(
        {"backend": "kimi", "backend_route_id": "other"},
        {"provider": "kimi", "backend_session_id": "native", "backend_route_id": ""},
    )
    target = resident_restart_domain._restart_target({}, source, "kimi", "kimi")
    assert target.same_route and target.route == ""


def test_new_resident_and_explicit_auto_switch_select_for_requested_model_and_effort(monkeypatch):
    from management_portal.execution.accounts import registrations, selection
    from management_portal.society_service.resident import registration_domain
    from tests.support.account_selection_test_support import account

    rows = sorted((row for row in registrations.registrations("codex")
                   if row["kind"] == "subscription_login"), key=lambda row: row["account_id"])
    first, second = rows[:2]
    samples = [dict(account(row["account_id"]), backend_route_id=row["route_id"]) for row in (first, second)]
    samples[0]["selection_catalog"]["efforts_by_model"]["model"] = ["low"]
    monkeypatch.setattr(selection, "observations", lambda: samples)
    settings = {"account_selection": "auto", "model": "model", "reasoning_effort": "high"}
    target = resident_restart_domain._restart_target(settings, {"account_id": ""}, "codex", "codex")
    assert target.route == second["route_id"]
    assert registration_domain._registration_route({"runtime_settings": settings}, "codex") == target.route


def test_explicit_recovery_checks_cold_catalogs_in_quota_order(monkeypatch):
    """重启后仅按额度核实有权限和空位的订阅，首个匹配后停止，后台不额外查询。"""
    from management_portal.society_service.family.low_quota import preferred_account
    from management_portal.society_service.resident import automatic_models
    from tests.support.account_selection_test_support import account

    rows = [account("source", 0), account("denied", 100), dict(account("busy", 99), active_count=2),
            account("small", 22), account("changed", 90), account("unknown", 89), account("best", 85)]
    for row in rows:
        row["selection_catalog"] = {}
    requests = []

    def read(backend, account_id):
        requests.append(account_id)
        if account_id == "unknown":
            raise ValueError("catalog unavailable")
        return {"account_id": account_id, "backend_route_id": "old" if account_id == "changed" else account_id,
                "models": ["model"], "efforts_by_model": {"model": ["high"]}}

    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(runtime_catalog=read))
    monkeypatch.setattr(automatic_models.backends, "usable",
                        lambda principal, group: [a for a in group if a["account_id"] != "denied"])
    settings = {"model": "model", "reasoning_effort": "high"}
    assert not preferred_account(settings, rows[0], rows, principal="resident_test")
    assert not requests
    selected = preferred_account(settings, rows[0], rows, principal="resident_test",
                                 catalog_reader=automatic_models.migration_catalog)
    assert selected["account_id"] == "best"
    assert requests == ["changed", "unknown", "best"]
    assert all(not row["selection_catalog"] for row in rows)
