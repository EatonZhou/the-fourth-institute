"""Provider-declared quota pools preserve native percentages and isolation.

:module: execution.providers
:importance: P1
"""
from types import SimpleNamespace
from unittest.mock import Mock

from management_portal.execution.accounts.adapters import ClaudeAccounts, CodexAccounts
from management_portal.execution.providers.antigravity_accounts import quota_windows
import pytest


@pytest.fixture(autouse=True)
def separate_kept_model_windows(monkeypatch):
    monkeypatch.setattr(ClaudeAccounts, "_passive_routes", set())


@pytest.fixture
def claude_subscription(monkeypatch, tmp_path):
    from management_portal.execution.accounts import registrations as account_registrations

    registration = {
        "account_id": "claude_fixture", "route_id": "fixture", "kind": "subscription_login",
        "max_concurrency": 1, "config": {"account_dir": str(tmp_path)},
    }
    monkeypatch.setattr(account_registrations, "registrations", lambda _: [registration])
    adapter = ClaudeAccounts()
    return adapter, adapter.resolve("fixture", {})


def test_claude_cache_is_read_passively_only_after_the_daemon_says_it_can(monkeypatch, claude_subscription):
    """An older daemon starts /usage on every read, so passive reads wait for native_refresh_optional."""
    from management_portal.execution.providers import claude_code_client
    client = Mock()
    client.account_usage.return_value = {"quota_status": "available", "rate_limits": []}
    monkeypatch.setattr(claude_code_client, "shared_client", lambda route_id: client)
    adapter, account = claude_subscription
    assert not adapter.observes_passively(account)
    adapter.observe(account)
    assert not adapter.observes_passively(account)
    client.account_usage.return_value = {**client.account_usage.return_value, "native_refresh_optional": True}
    adapter.observe(account)
    assert adapter.observes_passively(account)


def test_codex_subscription_windows_share_pool_without_changing_readings(monkeypatch):
    from management_portal.execution.providers import codex_app_server_client
    client = Mock()
    client.request.return_value = {"rateLimits": {
        "primary": {"usedPercent": 0, "windowDurationMins": 300},
        "secondary": {"usedPercent": 100, "windowDurationMins": 10080}}}
    monkeypatch.setattr(codex_app_server_client, "client_for_socket", lambda _: client)
    adapter = CodexAccounts.__new__(CodexAccounts)
    adapter.registry = Mock()
    adapter.registry.get.return_value = SimpleNamespace(kind="subscription_login", socket_path="/unused")
    windows = adapter.observe(SimpleNamespace(route_id="test"))["rate_limits"]
    assert [w["remaining_percent"] for w in windows] == [100, 0]
    assert {w["quota_group"] for w in windows} == {"codex"}


def test_claude_model_specific_limits_do_not_block_the_common_pool(monkeypatch, claude_subscription):
    from management_portal.execution.providers import claude_code_client
    windows = [{"id": "five_hour", "remaining_percent": 100},
               {"id": "seven_day", "remaining_percent": 0},
               {"id": "seven_day_sonnet", "remaining_percent": 0}]
    client = Mock()
    client.account_usage.return_value = {"quota_status": "available", "rate_limits": windows}
    monkeypatch.setattr(claude_code_client, "shared_client", lambda route_id: client)
    adapter, account = claude_subscription
    result = adapter.observe(account)["rate_limits"]
    assert [w["quota_group"] for w in result] == ["claude", "claude", "seven_day_sonnet"]
    assert [w["remaining_percent"] for w in result] == [100, 0, 0]
    assert all("quota_group" not in w for w in windows)


def test_claude_fable_pool_neither_closes_the_account_nor_keeps_a_native_label(monkeypatch, claude_subscription):
    """An exhausted or unreadable Fable weekly pool leaves the account schedulable; labels follow window ids."""
    from management_portal.execution.providers import claude_code_client
    client = Mock()
    client.account_usage.return_value = {"quota_status": "available", "rate_limits": [
        {"id": "five_hour", "label": "5 小时", "remaining_percent": 80, "observed_at_unix": 1, "fresh_until": 2},
        {"id": "seven_day", "label": "每周", "remaining_percent": 90, "observed_at_unix": 1, "fresh_until": 2},
        {"id": "seven_day_overage_included", "label": "额外每周额度", "remaining_percent": 0}]}
    monkeypatch.setattr(claude_code_client, "shared_client", lambda route_id: client)
    adapter, account = claude_subscription
    result = adapter.observe(account)
    assert [w["label"] for w in result["rate_limits"]] == ["5 小时", "每周", "Fable 每周"]
    assert result["quota"]["remaining_percent"] == 80
    assert result["quota"]["complete"] is True
    assert [w["window"] for w in result["quota"]["windows"]] == ["five_hour", "seven_day"]
    client.account_usage.return_value["rate_limits"][2]["remaining_percent"] = None
    assert adapter.observe(account)["quota"]["status"] == "available"


def test_claude_passive_observation_never_starts_a_usage_read(monkeypatch, claude_subscription):
    """A passive read asks the daemon for its cache with native_refresh=False and skips the login probe."""
    from management_portal.execution.providers import claude_code_client
    client = Mock()
    client.account_usage.return_value = {"quota_status": "stale", "quota_error": "x", "rate_limits": []}
    monkeypatch.setattr(claude_code_client, "shared_client", lambda route_id: client)
    from management_portal.execution.accounts import login as account_login
    probe = Mock(side_effect=AssertionError("A passive observation must not probe login"))
    monkeypatch.setattr(account_login, "provider_logged_in", probe)
    adapter, account = claude_subscription
    adapter.observe(account, passive=True)
    client.account_usage.assert_called_once_with(account.route_id, native_refresh=False)
    probe.assert_not_called()


def test_claude_adapter_returns_native_readings_without_own_retention_cache(monkeypatch, claude_subscription):
    """Durable monitor replay owns retention, not a second adapter memory cache."""
    from management_portal.execution.providers import claude_code_client
    common = [{"id": "five_hour", "remaining_percent": 80}, {"id": "seven_day", "remaining_percent": 90}]
    fable = {"id": "seven_day_overage_included", "remaining_percent": 96, "resets_at": 2000, "observed_at": "t0"}
    client = Mock()
    client.account_usage.return_value = {"quota_status": "available", "rate_limits": [*common, fable]}
    monkeypatch.setattr(claude_code_client, "shared_client", lambda route_id: client)
    adapter, account = claude_subscription
    adapter.observe(account)
    client.account_usage.return_value = {"quota_status": "available", "rate_limits": common}
    assert [w["id"] for w in adapter.observe(account)["rate_limits"]] == ["five_hour", "seven_day"]


def test_antigravity_uses_native_sections_to_keep_model_pools_independent():
    report = ("### Quota Limits\n- **Gemini Models**\n"
              "  - **Five Hour Limit Remaining:** 100% remaining\n"
              "  - **Weekly Limit Remaining:** 0% remaining\n"
              "- **Gemini 4 Argon**\n"
              "  - **Gemini 4 Argon Weekly Limit:** 50% remaining\n"
              "- **Claude and GPT models**\n"
              "  - **Weekly Limit Remaining:** 0% remaining\n")
    windows = quota_windows(report, 123)
    assert [w["quota_group"] for w in windows] == [
        "Gemini Models", "Gemini Models", "Gemini 4 Argon", "Claude and GPT models"]
    assert [w["remaining_percent"] for w in windows] == [100, 0, 50, 0]


def test_native_quota_recovery_requires_new_positive_windows_for_the_selected_model():
    """Antigravity 的用量拒绝须由同模型组的新读数恢复。"""
    from management_portal.execution.accounts.quota import model_quota_recovered

    weekly = dict(quota_group="Gemini Models", observed_at=101, remaining_percent=100, resets_at=400)
    short = dict(weekly, resets_at=250)
    shared = dict(weekly, quota_group="Claude and GPT models", remaining_percent=0)
    special = dict(weekly, quota_group="Gemini 4 Argon", remaining_percent=0)
    account = dict(provider="antigravity", status="ok", quota_reserve={},
                   rate_limits=[weekly, short, shared, special])

    def recovered(model="gemini-4-neon-high", **changes):
        return model_quota_recovered({**account, **changes}, model, rejected_at=100, now=200)

    assert recovered()
    assert not recovered("gemini-4-argon-high")
    assert not recovered("claude-opus")
    assert not recovered("gpt-5")
    assert not recovered("")
    assert not recovered("unknown")
    assert not recovered(enabled=False)
    assert not recovered(status="unavailable")
    assert not recovered(provider="codex")
    assert not recovered(quota_reserve={"used_up": True})
    assert not recovered(rate_limits=[shared, special])
    for invalid in (dict(observed_at=100), dict(observed_at=201), dict(observed_at=None),
                    dict(remaining_percent=0), dict(remaining_percent=None), dict(remaining_percent=True),
                    dict(stale=True), dict(resets_at=200), dict(resets_at="invalid")):
        assert not recovered(rate_limits=[weekly, {**short, **invalid}, shared]), invalid
    assert recovered("claude-opus", rate_limits=[dict(shared, remaining_percent=1)])
