"""Quota-switch preference is Resident policy, not a Provider parameter.

:module: resident.session
:design: decision_ccbb1cac24aa, decision_d40f59f5508f
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.resident import runtime_settings as resident_runtime_settings
from management_portal.society_service.resident import catalog as resident_catalog, execution_domain as resident_execution_domain, runtime_domain as resident_runtime_domain, restart_domain as resident_restart_domain, runtime_payload as resident_runtime_payload, settings_contract as resident_settings_contract
from management_portal.society_service.errors import LineageConflictError
from tests.support.resident_execution_test_support import resident_record  # noqa: F401


def test_quota_setting_roundtrip_cas_and_no_provider_io(resident_record, monkeypatch):
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    def unexpected(*args, **kwargs):
        pytest.fail("Changing quota policy must not contact a Provider")
    adapter = type(AGENT_PROVIDERS["codex"].runtime_adapter())
    monkeypatch.setattr(adapter, "validate_updates", unexpected)
    rid = resident_record["resident_id"]
    read = lambda: resident_execution_domain.read_resident_runtime_settings(rid, "CASE-A")
    initial = read()
    assert initial["runtime_settings"]["auto_switch_on_quota"] is True
    assert initial["runtime_settings"]["quota_alert_percent"] == 3
    assert initial["runtime_settings"]["quota_candidate_percent"] == 15
    assert initial["runtime_settings"]["emergency_switch_on_quota"] is False
    assert initial["runtime_settings"]["emergency_switch_order"] == []
    preference = {"quota_alert_percent": 4, "quota_candidate_percent": 17,
                  "quota_model_order": [{"kind": "claude:subscription_login", "model": "z"},
                                       {"kind": "claude:subscription_login", "model": "a", "enabled": False}],
                  "quota_account_order": ["codex_b", "codex_a"]}
    for enabled in (True, False):
        before = read()
        result = resident_execution_domain.change_resident_runtime_settings(rid, "CASE-A", {
            "expected_revision": before["settings_revision"],
            "runtime_settings": {**preference, "auto_switch_on_quota": enabled, "emergency_switch_on_quota": enabled,
                                 "emergency_switch_order": ["claude:subscription_login"]},
        })
        assert result["runtime_settings"]["auto_switch_on_quota"] is enabled
        assert result["quota_switch"]["auto_switch_on_quota"] is enabled
        assert read()["runtime_settings"]["emergency_switch_order"] == ["claude:subscription_login"]
        assert preference.items() <= read()["runtime_settings"].items()
        assert result["next_turn_fields"] == []
        assert resident_catalog.get_catalog().state_store.read_resident_execution_settings(rid)["auto_switch_on_quota"] is enabled
        assert read()["settings_revision"] == result["settings_revision"]
    with pytest.raises(LineageConflictError):
        resident_execution_domain.change_resident_runtime_settings(rid, "CASE-A", {
            "expected_revision": initial["settings_revision"], "runtime_settings": {"auto_switch_on_quota": True},
        })


@pytest.mark.parametrize("value", [None, 0, 1, "false", "true", {}])
def test_quota_setting_rejects_non_boolean(value):
    for normalize in (resident_runtime_payload.runtime_settings_updates_from_payload,
                      resident_runtime_settings.normalize_settings,
                      resident_settings_contract.split_runtime_settings):
        with pytest.raises(ValueError, match="auto_switch_on_quota"):
            normalize({"auto_switch_on_quota": value})


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("provider", ["claude", "provider_api"])
def test_quota_setting_survives_cross_provider_target(enabled, provider, monkeypatch):
    # Exercise the actual target projection while isolating catalog and session I/O.
    monkeypatch.setattr(resident_runtime_domain, "read_resident_runtime_settings",
                        lambda _: {"auto_switch_on_quota": enabled, "model": "source"})
    # Use the common native adapter via the actual Provider definition.
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    definition = AGENT_PROVIDERS[provider] if provider != "provider_api" else None
    if definition:
        monkeypatch.setattr(type(definition), "catalog", lambda *args: {"models": ["target"], "default_model": "target"})
    monkeypatch.setattr(resident_runtime_domain, "resident_runtime_settings_from_register_payload",
                        lambda record, payload, actor, now: resident_runtime_settings.normalize_settings(payload["runtime_settings"]))
    target = SimpleNamespace(definition=definition, provider=provider, route="test", source_provider="codex")
    result = resident_restart_domain._target_runtime_settings({}, {}, target, "CASE-A")
    assert result["auto_switch_on_quota"] is enabled


def test_quota_setting_merge_preserves_absence_and_false():
    assert "auto_switch_on_quota" not in resident_runtime_settings.merge_settings({}, {"model": "a"})
    merged = resident_runtime_settings.merge_settings({"auto_switch_on_quota": True}, {"auto_switch_on_quota": False})
    execution, harness = resident_settings_contract.split_runtime_settings(merged)
    assert resident_settings_contract.runtime_settings_from_parts(execution, harness)["auto_switch_on_quota"] is False

def test_fork_resets_quota_policy_even_if_target_also_has_settings():
    settings = {"model": "original", "auto_switch_on_quota": True, "emergency_switch_on_quota": True,
                "emergency_switch_order": ["codex:subscription_login"], "quota_switch_strategy": "legacy"}
    child = resident_runtime_domain.fork_runtime_settings(settings, settings, actor="test", updated_at="")
    assert child["model"] == settings["model"]
    assert child["auto_switch_on_quota"] is True
    assert child["emergency_switch_on_quota"] is False
    assert (child["quota_alert_percent"], child["quota_candidate_percent"]) == (3, 15)
    assert child["emergency_switch_order"] == []
    assert child.get("quota_switch_strategy") is None
    assert settings["emergency_switch_on_quota"]


@pytest.mark.parametrize("invalid", [
    {"quota_model_order": [{"kind": "codex:subscription_login", "model": "m"}] * 2},
    {"quota_model_order": [{"kind": "bad", "model": "m"}]},
    {"quota_alert_percent": True}, {"quota_candidate_percent": -1}, {"quota_candidate_percent": 101},
    {"quota_account_order": ["duplicate", "duplicate"]},
    {"quota_model_order": [{"kind": "codex:subscription_login"}]},
    {"quota_model_order": [{"kind": "codex:subscription_login", "model": 1}]},
])
def test_quota_policy_rejects_invalid_preferences(invalid):
    with pytest.raises(ValueError):
        resident_runtime_payload.runtime_settings_updates_from_payload(invalid)


def test_restart_cannot_replace_selected_model_with_catalog_default(monkeypatch):
    monkeypatch.setattr(resident_runtime_domain, "read_resident_runtime_settings",
                        lambda _: {"model": "astra", "auto_switch_on_quota": False})
    adapter = SimpleNamespace(reconcile=lambda *_: {"model": "luna"})
    definition = SimpleNamespace(runtime_adapter=lambda: adapter)
    target = SimpleNamespace(definition=definition, provider="codex", route="one", source_provider="codex")
    with pytest.raises(ValueError, match="astra"):
        resident_restart_domain._target_runtime_settings({}, {}, target, "CASE-A")


def test_restore_recorded_model_only_with_revision(resident_record):
    from management_portal.society_service.resident import model_history
    rid = resident_record["resident_id"]
    store = resident_catalog.get_catalog().state_store
    existing = store.read_resident_execution_settings(rid)
    saved = {**existing, "model": "historic-astra", "reasoning_effort": "high", "service_tier": "priority"}
    store.write_resident_execution_settings(rid, saved)
    resident_runtime_domain.write_resident_runtime_settings(
        resident_record, {**existing, "model": "new-default", "service_tier": "", "auto_switch_on_quota": False})
    entry = model_history.history(rid)[0]
    assert entry["model"] == "historic-astra"
    rev = resident_execution_domain.read_resident_runtime_settings(rid, "CASE-A")["settings_revision"]
    change = {"runtime_settings": {"restore_model_from_cursor": entry["cursor"]}}
    write = resident_execution_domain.change_resident_runtime_settings
    with pytest.raises(ValueError):
        write(rid, "CASE-A", change)
    result = write(rid, "CASE-A", {**change, "expected_revision": rev})
    assert model_history.options(result["runtime_settings"]) == model_history.options(saved)
    assert result["runtime_settings"]["auto_switch_on_quota"] is False
    with pytest.raises(LineageConflictError):
        write(rid, "CASE-A", {**change, "expected_revision": rev})


@pytest.mark.parametrize("field,value", [("model","astra"), ("reasoning_effort","xhigh"), ("service_tier","priority")])
def test_native_options_cannot_drift(field, value):
    from management_portal.execution.resident.configuration import require_selected_options
    with pytest.raises(ValueError, match=value):
        require_selected_options({field: value}, {field: ""})
    require_selected_options({}, {field: value})
