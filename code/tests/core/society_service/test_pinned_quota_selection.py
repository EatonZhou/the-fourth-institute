"""Pinned subscription recovery preserves model and uses available account capacity.

:module: platform.core
"""
from copy import deepcopy

from management_portal.execution.accounts.selection import recommend_backend_routes, same_model_candidates
from management_portal.society_service.resident.account_policy import fallback_account
from tests.support.account_selection_test_support import account, api_account


def test_lower_load_and_stable_tie():
    source, busy, fuller = account("source", 0), account("busy", 90), account("fuller", 80)
    busy["active_count"] = 1
    assert same_model_candidates([source, busy, fuller], source, model="model", effort="high") == [busy, fuller]
    busy["active_count"] = busy["max_concurrency"]
    assert same_model_candidates([source, busy, fuller], source, model="model", effort="high") == [fuller]
    busy["active_count"] = 1
    busy["quota_reserve"] = deepcopy(fuller["quota_reserve"])
    assert same_model_candidates([busy, fuller], source, model="model") == [fuller, busy]
    tie = account("tie", 80)
    assert same_model_candidates([tie, fuller], source, model="model")[0] == fuller


def test_manual_backend_recommends_only_offered_routes_and_keeps_empty_accounts():
    routes = [{"account_id": name, "backend_route_id": name + "-route"} for name in ("busy", "idle", "empty")]
    backend = {"routes": routes}
    for busy_quota, idle_quota, expected in [
        (95, 21, "busy-route"), (95, 20, "busy-route"), (18, 19, "idle-route"), (0, 0, None),
    ]:
        busy = dict(account("busy", busy_quota), active_count=1, max_concurrency=2)
        samples = [busy, account("idle", idle_quota), account("empty", 0), account("other", 100)]
        recommend_backend_routes([backend], samples)
        assert backend["recommended_route"] == expected
        assert len(backend["routes"]) == 3


def test_scope_and_evidence_are_required():
    source, good = account("source", 0), account("good", 70)
    invalid = []
    for field, value in [("enabled", False), ("login_state", "unknown"), ("provider", "claude")]:
        row = deepcopy(good)
        row[field] = value
        invalid.append(row)
    for field in ["selection_catalog"]:
        row = deepcopy(good)
        row[field]["fresh"] = False
        invalid.append(row)
    invalid.append(api_account())
    assert same_model_candidates(invalid, source, model="model", effort="high") == []
    assert fallback_account([source, good, *invalid], "codex", "source", [],
                            model="model", effort="high") == good
    assert fallback_account([source, good], "codex", "source", [], model="missing") == {}


def test_fixed_switch_does_not_use_site_priority(monkeypatch):
    from management_portal.society_service.family.role_intake import auto_migration_priority
    assert auto_migration_priority({"execution_settings": {
        "auto_switch_on_quota": True, "account_selection": "fixed", "quota_switch_strategy":"same_provider_model"}}) == []


def test_legacy_fixed_true_has_no_emergency_order(monkeypatch):
    from management_portal.society_service.family import role_intake as family_quota
    for strategy in ({},{'quota_switch_strategy':'legacy'}):
        record={'execution_settings':{'auto_switch_on_quota':True,'account_selection':'fixed',**strategy}}
        assert family_quota.auto_migration_priority(record)==[]


def test_retired_strategy_requires_explicit_migration():
    import pytest
    from management_portal.society_service.resident.settings_contract import runtime_settings_from_parts
    with pytest.raises(ValueError, match="Unsupported Resident execution settings: quota_switch_strategy"):
        runtime_settings_from_parts({"quota_switch_strategy": "legacy"}, {})
