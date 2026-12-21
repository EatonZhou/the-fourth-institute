"""
:module: resource.service
"""
from datetime import datetime, timedelta, timezone
import json
import urllib.error
from unittest.mock import Mock

import pytest

from management_portal.execution.accounts.resources import home_account_resources, with_account_resources
from management_portal.execution.providers import balance_adapters as native
from management_portal.execution.accounts.accounts import default_execution_accounts


def test_shared_billing_preserves_each_execution_identity():
    """共用计费账号的多个执行账号各自保留账号身份并得到独立的余额副本"""
    source = {'id': 'shared', 'status': 'ok', 'metric_kind': 'balance', 'display': '0 CNY', 'amount': 0, 'currency': 'CNY'}
    accounts = [{'account_id': name, 'billing_account_id': 'shared', 'balance': source} for name in ('adapter_a', 'adapter_b', 'shared')]
    result = with_account_resources(accounts, {})
    assert [row['account_id'] for row in result] == ['adapter_a', 'adapter_b', 'shared']
    assert all(row['balance']['amount'] == 0 and row['balance']['source_account_id'] == 'shared' for row in result)
    assert result[0]['balance'] is not result[1]['balance']
    assert 'source_account_id' not in source


def test_empty_execution_accounts_do_not_create_balance_rows():
    """没有执行账号时不生成余额行"""
    assert with_account_resources([], {}) == []


def test_stale_and_missing_balance_never_become_fresh_or_zero():
    """缺失余额保持加载中，读取失败的余额标为过期，一小时前成功读取的余额仍有效"""
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    result = with_account_resources([
        {'account_id': 'missing', 'billing_account_id': 'missing', 'status': 'loading'},
        {'account_id': 'failed', 'balance': {'id': 'failed', 'status': 'unavailable', 'stale': True, 'display': '$3', 'updated_at': past}},
        {'account_id': 'old', 'balance': {'id': 'old', 'status': 'ok', 'display': '$4', 'updated_at': past}},
    ], {})
    assert result[0]['balance']['status'] == 'loading' and 'display' not in result[0]['balance']
    assert result[1]['balance']['stale'] and result[1]['balance']['display'] == '$3'
    # Only a failed read marks a balance stale; an hour-old successful read stays current.
    assert result[2]['balance']['stale'] is False and result[2]['balance']['display'] == '$4'


def test_billing_reads_a_shared_account_once_and_collects_fx(monkeypatch):
    """共用计费账号的余额只读取一次，并同时收集汇率快照"""
    from management_portal.execution.accounts import exchange_rates as fx
    calls = []
    monkeypatch.setattr(native, 'entries', lambda: [{'id': 'shared'}])
    monkeypatch.setattr(native, '_fetch_provider_balance', lambda entry: calls.append(entry['id']) or {
        'id': 'shared', 'status': 'ok', 'currency': 'USD', 'amount': 1})
    monkeypatch.setattr(fx, 'collect', lambda currencies, previous: {'rates': {'USD': 7}})
    billing = native.BillingObservations()
    assert billing.observe('shared') == billing.observe('shared')
    assert calls == ['shared']
    assert billing.exchange_rates_snapshot() == {'rates': {'USD': 7}}


def test_native_billing_normalization_preserves_zero_and_debt():
    """kimi、DeepSeek、OpenRouter 余额归一化保留 0 和负余额，缺失额度显示为空"""
    assert native._normalize_kimi_balance({'data': {'available_balance': 0}})['display'] == '0 CNY'
    assert native._normalize_kimi_balance({'data': {'available_balance': 62.235577}})['amount'] == 62.235577
    assert native._normalize_deepseek_balance({'balance_infos': [{'currency': 'CNY', 'total_balance': 0}]})['amount'] == 0
    assert native._normalize_openrouter_credits({'data': {}})['amount'] is None
    assert native._normalize_openrouter_credits({'data': {'total_credits': 1, 'total_usage': 2}})['display'] == '$-1.00'
    assert native._normalize_openrouter_credits({'data': {}})['display'] == ''


def test_registered_adapters_declare_billing_identity(monkeypatch):
    """注册的模型 API 为 kimi、DeepSeek、dsh 执行账号声明计费账号，codex 账号无计费账号"""
    from management_portal.execution.providers import kimi_code_server
    from tests.support.model_api_test_support import DEEPSEEK_PRIMARY, KIMI_PRIMARY, register_apis

    monkeypatch.setattr(kimi_code_server, "settings", lambda: {"provider_profile": "kimi_primary"})

    register_apis(KIMI_PRIMARY, {**DEEPSEEK_PRIMARY, "routes": [{"backend": "dsh", "route_id": "deepseek"}]})
    accounts = {a.account_id: a for a in default_execution_accounts().accounts()}
    assert accounts['kimi_default'].billing_account_id == 'kimi_primary'
    assert accounts['deepseek_primary'].billing_account_id == 'deepseek_primary'
    assert accounts['dsh_deepseek'].billing_account_id == 'deepseek_primary'
    assert accounts['codex_zero'].billing_account_id == ''

def test_exchange_rate_snapshot_does_not_wait_for_network_refresh(monkeypatch):
    """读取汇率快照不等待正在进行的网络刷新，刷新完成后返回新样本"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from management_portal.execution.providers import balance_adapters as balances; from management_portal.execution.accounts import exchange_rates as account_exchange_rates
    entered, release = Event(), Event()
    monkeypatch.setattr(balances, "entries", lambda: [{"id": "billing", "provider": "deepseek"}])
    monkeypatch.setattr(balances, "_fetch_provider_balance", lambda entry: {"currency": "USD", "status": "ok"})
    def collect(currencies, previous):
        entered.set()
        assert release.wait(3)
        return {"sample": "new"}
    monkeypatch.setattr(account_exchange_rates, "collect", collect)
    observations = balances.BillingObservations()
    with ThreadPoolExecutor(max_workers=2) as pool:
        observing = pool.submit(observations.observe, "billing")
        try:
            assert entered.wait(2)
            assert pool.submit(observations.exchange_rates_snapshot).result(timeout=1) == {}
        finally:
            release.set()
        observing.result(timeout=2)
    assert observations.exchange_rates_snapshot() == {"sample": "new"}


def test_generic_api_balance_is_unsupported_without_using_its_key(monkeypatch):
    """通用代理的余额能力未知时不读取密钥、不请求原生计费接口，也不推断聊天失败。"""
    entry = {'id': 'proxy', 'provider': 'openai', 'enabled': True, 'base_url': 'https://proxy.invalid/v1'}
    monkeypatch.setattr(native.shared_ai_provider_registry, 'entries', lambda: [entry])
    secret = Mock(side_effect=AssertionError('No billing protocol declared'))
    monkeypatch.setattr(native.shared_ai_provider_registry, 'secret_path', secret)
    from management_portal.execution.accounts import exchange_rates as fx
    monkeypatch.setattr(fx, 'collect', lambda *a: {})
    observed = native.BillingObservations().observe('proxy')
    assert observed['status'] == 'not_supported'
    assert observed['reason'] == 'unsupported_provider'
    assert 'amount' not in observed and 'is_available' not in observed
    account = with_account_resources([{'status': 'ok', 'balance': observed}], {})[0]
    assert account['status'] == 'ok'
    assert account['balance']['reason'] == 'unsupported_provider'
    secret.assert_not_called()


@pytest.mark.parametrize('code,reason', [(404, 'unsupported_endpoint'), (405, 'unsupported_endpoint'),
                                       (401, 'unauthorized'), (403, 'unauthorized'), (503, 'unavailable')])
def test_billing_failure_preserves_previous_amount_and_sanitizes_error(monkeypatch, code, reason):
    """余额接口缺失、无授权和暂时故障分别反馈，保留旧读数但不暴露上游正文。"""
    from management_portal.execution.accounts import exchange_rates as fx
    monkeypatch.setattr(fx, 'collect', lambda *a: {})
    monkeypatch.setattr(native, 'entries', lambda: [{'id': 'api'}])
    def fail(entry):
        raise urllib.error.HTTPError('https://private.invalid/?key=SECRET', code, 'SECRET BODY', {}, None)
    monkeypatch.setattr(native, '_fetch_provider_balance', fail)
    billing = native.BillingObservations()
    billing._samples['api'] = ({'id': 'api', 'status': 'ok', 'amount': 12, 'display': '12 CNY',
                                'currency': 'CNY', 'updated_at': '2026-10-22T00:00:00Z'}, -1000)
    result = billing.observe('api')
    assert result['reason'] == reason and result['http_status'] == code
    assert result['stale'] and result['status'] == 'unavailable' and result['amount'] == 12
    assert result['updated_at'] == '2026-10-22T00:00:00Z'
    assert 'SECRET' not in json.dumps(result)


def test_deepseek_proxy_non_balance_response_is_not_a_successful_zero(monkeypatch):
    """HTTP 200 的代理错误对象不能被当成余额为零或成功的余额观察。"""
    from management_portal.execution.accounts import exchange_rates as fx
    entry = {'id': 'api', 'provider': 'deepseek', 'base_url': 'https://proxy.invalid/v1'}
    monkeypatch.setattr(native, 'entries', lambda: [entry])
    monkeypatch.setattr(native.shared_ai_provider_registry, 'secret_path', lambda item: 'fixture')
    monkeypatch.setattr(native.shared_ai_provider_registry, 'read_secret', lambda path: 'fixture')
    monkeypatch.setattr(native, '_read_json_response', lambda *a: {'error': 'SECRET upstream response'})
    monkeypatch.setattr(fx, 'collect', lambda *a: {})
    result = native.BillingObservations().observe('api')
    assert result['reason'] == 'invalid_response' and result['status'] == 'unavailable'
    assert 'amount' not in result and 'SECRET' not in json.dumps(result)


def test_home_keeps_scheduler_limits_on_individual_api_routes():
    source = [{"account_id": name, "billing_account_id": "api", "max_concurrency": limit,
               "dispatch_interval_min_seconds": 2, "dispatch_interval_max_seconds": 6,
               "private_config": "must not enter the summary"}
              for name, limit in [("direct", 4), ("harness", 8)]]
    rows = home_account_resources(source, {})
    assert len(rows) == 1
    assert rows[0]["execution_accounts"] == [
        {key: row[key] for key in ("account_id", "max_concurrency", "dispatch_interval_min_seconds", "dispatch_interval_max_seconds")}
        for row in source]
    assert "max_concurrency" not in rows[0], "the API itself has no route concurrency limit"
    rows[0]["execution_accounts"][0]["max_concurrency"] = 12
    assert source[0]["max_concurrency"] == 4


def test_home_groups_harness_routes_by_billing_api_without_adding_balances():
    balance = {'id': 'deepseek', 'status': 'ok', 'display': '0 CNY', 'amount': 0, 'currency': 'CNY'}
    subscription = {'account_id': 'claude_one', 'kind': 'subscription_login', 'rate_limits': [{'remaining_percent': 50}]}
    rows = home_account_resources([subscription, *[
        {'account_id': name, 'billing_account_id': 'deepseek', 'balance': balance}
        for name in ('deepseek', 'dsh_deepseek', 'deepseek-opencode')]], {})
    assert len(rows) == 2 and subscription.items() <= rows[0].items()
    assert rows[0]["quota_windows"][0]["remaining_percent"] == 50
    api = rows[1]
    assert api['account_id'] == 'deepseek' and api['details_scope'] == 'model_api'
    assert api['execution_account_ids'] == ['deepseek', 'dsh_deepseek', 'deepseek-opencode']
    assert api['balance']['amount'] == 0
    assert balance == {'id': 'deepseek', 'status': 'ok', 'display': '0 CNY', 'amount': 0, 'currency': 'CNY'}


def _subscription(provider, readings, **fields):
    return home_account_resources([{"kind": "subscription_login", "provider": provider,
                                    "rate_limits": readings, **fields}], {})[0]


def test_claude_projection_distinguishes_missing_windows_unknown_and_zero():
    weekly = {"id": "seven_day", "remaining_percent": 60, "resets_at": 123}
    short = {"id": "five_hour", "remaining_percent": None}
    extra = {"id": "unfamiliar", "remaining_percent": 45, "label": "Independent"}
    fable = "seven_day_overage_included"

    def visible(tier, *readings):
        account = _subscription("claude", readings, subscription={"tier": {"id": tier}})
        return [(w["id"], w["remaining_percent"]) for w in account["quota_windows"] if w["applicable"]]

    for readings in ([weekly], [weekly, short]):
        assert visible("ultra", *readings) == [("seven_day", 60), (fable, None)]
    assert visible("pro", weekly, {**short, "resets_at": 100}) == [("five_hour", None), ("seven_day", 60)]
    assert visible("pro", extra, {"id": fable, "remaining_percent": 25}, weekly,
                   {**short, "remaining_percent": 0}) == [
        ("five_hour", 0), ("seven_day", 60), (fable, 25), ("unfamiliar", 45)]
    assert visible("pro", weekly, short) == [("seven_day", 60)]
    assert short == {"id": "five_hour", "remaining_percent": None}


@pytest.mark.parametrize("provider, key, duration", [
    ("kimi", "limit7d", None), ("codex", "secondary", 10080), ("claude", "seven_day", None),
    ("antigravity", "Gemini Models/Weekly Limit Remaining", None), ("future", "arbitrary", 10080),
])
def test_projected_weekly_resets_and_unknown_readings(provider, key, duration):
    readings = [{"id": key, "remaining_percent": False, "window_duration_mins": duration, "resets_at": 123}]
    windows = _subscription(provider, readings)["quota_windows"]
    weekly = next(w for w in windows if w["id"] == key)
    assert weekly["summary"] and weekly["weekly"] and weekly["resets_at"] == 123
    assert weekly["status"] == "unknown" and weekly["remaining_percent"] is None


def test_subscription_estimate_is_region_and_time_scoped_and_does_not_change_quota(monkeypatch):
    from dataclasses import replace
    from management_portal.execution.accounts import subscription_pricing as pricing

    def row(region):
        return _subscription("kimi", [{"id": "limit7d", "remaining_percent": 2.17}],
                             subscription={"region": region, "tier": {"name": "Moderato", "id": "20"}})

    prices = pricing.subscription_usage("kimi").prices
    edition = prices["REGION_CN"]
    monkeypatch.setitem(prices, "REGION_CN", replace(edition, effective_at=100, expires_at=200))
    monkeypatch.setattr(pricing, "time", Mock(time=lambda: 100))
    reference = row("REGION_CN")
    estimate = reference["monthly_estimate"]
    assert (estimate["amount"], estimate["currency"], estimate["region"]) == (99, "CNY", "REGION_CN")
    assert estimate["version"] and estimate["source"] and estimate["effective_at"] == 100
    overseas = pricing.monthly_estimate("kimi", {"tier": {"name": "Moderato"}, "region": "REGION_OVERSEA"},
                                        now=edition.effective_at)
    assert (overseas["amount"], overseas["currency"]) == (19, "USD")
    for at, region in [(99, "REGION_CN"), (200, "REGION_CN"), (100, None), (100, "unknown")]:
        monkeypatch.setattr(pricing, "time", Mock(time=lambda: at))
        unknown = row(region)
        quote = unknown["monthly_estimate"]
        assert quote["status"] == "unknown" and quote["amount"] is None and quote["currency"] is None
        assert unknown["tier_label"] == "Moderato" and unknown["quota_windows"] == reference["quota_windows"]


@pytest.mark.parametrize("provider, plan, price", [
    ("codex", "promax", 500), ("claude", "max_20x", 200), ("antigravity", "g1-ultra-lite-tier", 100),
])
def test_public_monthly_reference_and_missing_plan(provider, plan, price):
    from management_portal.execution.accounts.subscription_pricing import monthly_estimate
    estimate = monthly_estimate(provider, {"tier": {"id": plan}}, now=1800000000)
    assert (estimate["amount"], estimate["currency"]) == (price, "USD")
    assert monthly_estimate(provider, {"tier": {"id": "future"}}, now=1800000000)["status"] == "unknown"


def test_failed_summary_preserves_stale_readings_and_reserved_exhaustion():
    from management_portal.web.views.agent_status_backend import _stale_accounts
    account = _subscription("claude", [{"id": "seven_day", "remaining_percent": 25}],
                            quota_reserve={"status": "reserved", "remaining_percent": 0,
                                           "windows": [{"window": "five_hour", "remaining_percent": 0}]})
    [failed] = _stale_accounts([account])
    assert [(w["id"], w["remaining_percent"], w["stale"]) for w in failed["quota_windows"] if w["applicable"]] == [
        ("five_hour", 0, True), ("seven_day", 25, True)]
    assert account["rate_limits"] == [{"id": "seven_day", "remaining_percent": 25}]


def test_provider_declaration_controls_usage_and_pricing_without_account_name_rules(monkeypatch):
    from types import SimpleNamespace
    from management_portal.execution.accounts.quota import supports_credits
    from management_portal.execution.providers.account_declarations import PriceList, SubscriptionUsage, UsageWindow
    from management_portal.execution.providers.declarations import DECLARATIONS, ProviderDeclaration

    def windows(readings, tier):
        yield UsageWindow(readings[1], label=tier["name"], weekly=True)
        yield UsageWindow(readings[0], summary=False)

    policy = SubscriptionUsage(
        windows=windows, show_refresh_cards=True, show_tier_id=False,
        default_region="local", price_tier_fields=("code",),
        prices={"local": PriceList("EUR", {"sample": 12}, "fixture", version="v1", effective_at=1)},
    )
    provider = ProviderDeclaration("example", "Example", frozenset(), (), subscription_usage=policy,
                                   account_kinds=("subscription_login",), paid_session_credits=True)
    monkeypatch.setitem(DECLARATIONS, provider.provider, provider)
    readings = [{"id": "detail", "remaining_percent": 0}, {"id": "main", "remaining_percent": 101}]
    subscription = {"tier": {"id": "internal", "name": "Public", "code": " SAMPLE "}}
    row = _subscription("example", readings, subscription=subscription)
    main, detail = row["quota_windows"]
    assert main["id"] == "main" and main["label_key"] == "Public" and main["weekly"]
    assert main["status"] == "unknown" and main["remaining_percent"] is None
    assert not detail["summary"] and detail["remaining_percent"] == 0
    assert row["show_refresh_cards"] and row["tier_detail"] is None
    assert row["monthly_estimate"] == {
        "status": "estimated", "region": "local", "currency": "EUR", "amount": 12,
        "version": "v1", "source": "fixture", "effective_at": 1, "expires_at": None,
    }
    assert supports_credits(SimpleNamespace(provider="example", kind="subscription_login"))
    assert not supports_credits(SimpleNamespace(provider="example", kind="api_profile"))
    unknown = _subscription("unregistered", readings, subscription=subscription)
    assert [w["id"] for w in unknown["quota_windows"]] == ["detail", "main"]
    assert unknown["monthly_estimate"]["status"] == "unknown"
    assert not unknown["show_refresh_cards"] and unknown["tier_detail"] == "internal"


def test_summary_labels_and_partial_pools_are_provider_owned():
    short = {"id": "primary", "window_duration_mins": 43200, "label": "Native"}
    assert _subscription("codex", [short])["quota_windows"][0]["label_key"] == "每月"
    assert _subscription("other", [short])["quota_windows"][0]["label_key"] == "Native"
    extra = {"id": "unseen", "remaining_percent": 0}
    partial = _subscription("antigravity", [extra])["quota_windows"]
    assert [w["group_label_key"] for w in partial[:-1]] == [None, None, "其他", "其他"]
    assert all(w["status"] == "unknown" for w in partial[:-1])
    assert partial[-1]["id"] == "unseen" and not partial[-1]["summary"]
    assert _subscription("antigravity", [])["quota_windows"] == []
    kimi = _subscription("kimi", [extra, {"id": "limit7d"}], subscription={"tier": {"id": "20", "name": "Plus"}})
    assert [(w["id"], w["summary"]) for w in kimi["quota_windows"]] == [("limit7d", True), ("unseen", False)]
    assert kimi["tier_detail"] is None and not kimi["show_refresh_cards"]
