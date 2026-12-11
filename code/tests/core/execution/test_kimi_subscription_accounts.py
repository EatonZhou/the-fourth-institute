"""Native Kimi subscription isolation, public device login and model selection.

:module: execution.providers
:importance: P1
"""
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace

import pytest

from management_portal.execution.providers import kimi_account_runtime as runtime, kimi_provider_catalog as catalog
from management_portal.execution.accounts import registrations as account_registrations; from management_portal.execution.providers.kimi import account_login as login
from management_portal.execution.accounts.accounts import ExecutionAccount, ExecutionAccounts


def test_kimi_runtime_catalog_distinguishes_login_from_unexpected_failures(monkeypatch, caplog):
    def request(method, path):
        assert (method, path) == ("GET", "auth")
        return {"managed_provider": {"status": "unauthenticated"}}

    def failed_request(method, path):
        raise OSError("native host unavailable")

    clients = {
        "kimi_logged_out": SimpleNamespace(_request=request),
        "kimi_broken": SimpleNamespace(_request=failed_request),
    }
    monkeypatch.setattr(runtime, "client_for_route", clients.__getitem__)
    monkeypatch.setattr(account_registrations, "registrations", lambda *_: [])

    class Adapter:
        provider = "kimi"

        def accounts(self):
            return tuple(ExecutionAccount(name, self.provider, name, name) for name in clients)

        def catalog(self, account):
            return catalog.catalog({"kind": "subscription_login", "route_id": account.route_id})

    execution_accounts = ExecutionAccounts((Adapter(),), provider_registry=SimpleNamespace(entries=lambda: []))
    result = execution_accounts.runtime_catalog(include_backends=True)
    kimi = next(row for row in result["backends"] if row["provider"] == Adapter.provider)
    assert kimi["routes"] == []
    logged_out, broken = [record for record in caplog.records if record.name == 'management_portal.execution.accounts.accounts']
    assert "kimi_logged_out" in logged_out.getMessage() and logged_out.exc_info is None
    assert "kimi_broken" in broken.getMessage() and broken.exc_info[0] is OSError


@pytest.mark.parametrize('busy', [False, True])
def test_runtime_retirement_uses_native_session_listing_busy_flag(busy):
    def request(method, path, **kwargs):
        assert (method, path) == ('GET', 'sessions?include_archive=true&page_size=100')
        return {'items': [{'id': 'native-session', 'busy': busy}]}
    def removed_status(_):
        pytest.fail('New native runtime removed the per-session status route')
    assert runtime._server_busy(SimpleNamespace(_request=request, get_status=removed_status)) is busy


def test_runtime_retirement_checks_later_pages_before_declaring_idle():
    paths = []
    def request(method, path, **kwargs):
        paths.append(path)
        if len(paths) == 1:
            return {"items": [{"id": "idle/one", "busy": False}], "has_more": True}
        return {"items": [{"id": "busy", "busy": True}], "has_more": False}
    assert runtime._server_busy(SimpleNamespace(_request=request))
    assert paths[-1].endswith("before_id=idle%2Fone")


def test_runtime_retirement_preserves_old_status_probe_and_errors():
    client = SimpleNamespace(_request=lambda *a, **kw: {'items': [{'id': 'old-session'}]},
                             get_status=lambda sid: {'busy': True})
    assert runtime._server_busy(client)
    def unavailable(sid):
        raise RuntimeError('Cannot establish native session state')
    client.get_status = unavailable
    with pytest.raises(RuntimeError, match='Cannot establish'):
        runtime._server_busy(client)


def test_subscription_registration_and_config_preserve_managed_credentials(tmp_path, monkeypatch):
    row = {"account_id": "kimi_sub", "provider": "kimi", "kind": "subscription_login", "config": {"account_dir": str(tmp_path / "accounts" / "kimi_sub")}}
    account_registrations._validate(row)
    config = tmp_path / "config.toml"
    content = b'[providers."managed:kimi-code"]\ntype="kimi"\n'
    config.write_bytes(content)
    monkeypatch.setattr(runtime.kimi_portal_tools, "install", lambda home: None)
    monkeypatch.setattr(catalog, "profile", lambda _: pytest.fail("Subscription used API credentials"))
    catalog.write_config(row, tmp_path)
    assert config.read_bytes() == content


def test_subscription_catalog_only_exposes_authenticated_managed_models(tmp_path, monkeypatch):
    from management_portal.execution.accounts.adapters import KimiAccounts
    row = {"account_id": "kimi_sub", "provider": "kimi", "kind": "subscription_login", "route_id": "subscription",
           "max_concurrency": 2, "config": {"account_dir": str(tmp_path / "accounts" / "kimi_sub")}}
    auth = {"managed_provider": {"status": "authenticated"}}
    config = {"default_model": "subscription-model", "models": {
        "subscription-model": {"provider": "managed:kimi-code", "max_context_size": 200000},
        "paid-api": {"provider": "custom"}}}
    client = SimpleNamespace(_request=lambda method, path: auth if path == "auth" else config)
    monkeypatch.setattr(runtime, "client_for_route", lambda route: client)
    assert catalog.catalog(row)["models"] == ["subscription-model"]
    accounts = KimiAccounts.__new__(KimiAccounts)
    accounts.entries = [row]
    assert accounts.accounts()[0].billing_account_id == ""
    assert accounts.accounts()[0].quota_policy == "reserve"
    auth["managed_provider"]["status"] = "expired"
    with pytest.raises(ValueError, match="订阅登录"):
        catalog.catalog(row)


class Store:
    def __init__(self):
        self.session = None
        self.state = "logged_out"
    def get(self, account): return self.session
    def begin(self, account, **kwargs):
        self.session = {"account_id": account, "state": "pending"}
        return self.session
    def transition(self, session, state, **kwargs):
        self.session = {**session, "state": state, **kwargs}
    def observe(self, account, state, **kwargs): self.state = state
    def login_state(self, account): return self.state


def test_device_flow_reuses_pending_code_and_observes_auth_cancel_expiry(monkeypatch):
    store = Store()
    flow = {"status": "pending", "user_code": "AAAA-BBBB", "verification_uri": "https://www.kimi.com/code/authorize_device",
            "expires_at": (login.now() + timedelta(minutes=20)).isoformat()}
    auth = {"managed_provider": {"status": "unauthenticated"}}
    calls = []
    def request(method, path, *args):
        calls.append((method, path))
        if path == "auth": return auth
        if method == "DELETE": flow["status"] = "cancelled"
        return flow
    monkeypatch.setattr(login, "_lock", lambda _: nullcontext())
    monkeypatch.setattr(login, "login_store", lambda: store)
    monkeypatch.setattr(login, "client_for_route", lambda _: SimpleNamespace(_request=request))
    row = {"account_id": "kimi_sub", "route_id": "sub"}
    opened = login.login(row, "open")
    assert opened["session"]["state"] == "awaiting_user"
    assert ("POST", "oauth/login") not in calls
    assert opened["session"]["requires_code_input"] is False
    flow["status"] = "authenticated"
    auth["managed_provider"]["status"] = "authenticated"
    assert login.login(row, "get")["session"]["state"] == "succeeded"
    assert store.state == "logged_in"
    flow["status"] = "pending"
    login.login(row, "open")
    assert login.login(row, "cancel")["session"]["state"] == "failed"
    assert ("DELETE", "oauth/login") in calls
    auth["managed_provider"]["status"] = "expired"
    assert login.login(row, "get")["login_state"] == "login_expired"
    flow.update(status="pending", verification_uri="https://untrusted.example/device")
    with pytest.raises(ValueError, match="authorization URL"):
        login.login(row, "open")


def test_subscription_hook_patch_never_writes_redacted_credentials(monkeypatch, tmp_path):
    calls = []
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        return {"providers": {"managed:kimi-code": {"has_api_key": True}}, "hooks": []}
    monkeypatch.setattr(runtime.kimi_portal_tools, "service_ready", lambda home: False)
    monkeypatch.setattr(runtime.kimi_portal_tools, "install", lambda home: None)
    client = SimpleNamespace(home=tmp_path, _request=request)
    assert runtime._subscription_tools({"kind": "subscription_login"}, client) is client
    assert set(calls[-1][2]) == {"hooks"}


def test_login_region_replaces_foreign_flow_but_reuses_same_region(monkeypatch):
    store, calls = Store(), []
    flow = {}
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if path == "auth":
            return {"managed_provider": {"status": "unauthenticated"}}
        if method == "POST":
            suffix = "com" if payload["region"] == "mainland-cn" else "ai"
            flow.update(status="pending", verification_uri=f"https://www.kimi.{suffix}/code/authorize_device",
                        user_code=suffix, expires_at=(login.now() + timedelta(minutes=20)).isoformat())
        return dict(flow)
    monkeypatch.setattr(login, "_lock", lambda _: nullcontext())
    monkeypatch.setattr(login, "login_store", lambda: store)
    monkeypatch.setattr(login, "client_for_route", lambda _: SimpleNamespace(_request=request))
    row = {"account_id": "kimi_sub", "route_id": "sub"}
    first = login.login(row, "get")
    assert first["session"] is None
    assert first["login_options"]["region"] == "mainland-cn"
    assert [r["id"] for r in first["login_options"]["regions"]] == ["mainland-cn", "global"]
    assert not any(method == "POST" for method, _, _ in calls)
    for region, code in [("global", "ai"), ("mainland-cn", "com"), ("global", "ai")]:
        before = sum(method == "POST" for method, _, _ in calls)
        opened = login.login(row, "open", region=region)
        assert opened["session"]["code"] == code
        assert opened["login_options"]["region"] == region
        assert sum(method == "POST" for method, _, _ in calls) == before + 1
        login.login(row, "open", region=region)
        login.login(row, "get")
        assert sum(method == "POST" for method, _, _ in calls) == before + 1
    with pytest.raises(login.InstructionError):
        login.login(row, "open", region="unsupported")
    # The native service can discard a flow before Portal's saved prompt expires.
    # The selector must still describe the .ai link the page is displaying.
    flow.clear()
    store.session["verification_url"] = "https://www.kimi.ai/code/authorize_device"
    assert login.login(row, "get")["login_options"]["region"] == "global"


def test_status_poll_returns_current_device_session_before_native_observation(monkeypatch):
    session = {"state": "awaiting_user", "started_at": "2026-01-01T12:00:00+00:00",
               "verification_url": "https://www.kimi.ai/device", "verification_code": "fixture"}
    monkeypatch.setattr(login, "login_store", lambda: SimpleNamespace(
        login_snapshot=lambda key: {"session": session, "login_state": "logged_out"}))
    calls = []
    monkeypatch.setattr(login._observations, "read", lambda key, probe, **opts: calls.append(key))
    monkeypatch.setattr(login, "_lock", lambda *_: pytest.fail("status poll took the login lock"))
    result = login.account_login({"account_id": "fixture"}, "get")
    assert result == {"session": session, "login_state": "logged_out", "option_values": {"region": "global"}}
    assert calls == [("fixture", session["started_at"])]


def test_login_region_contract_and_dispatch(monkeypatch):
    from management_portal.execution.accounts import login as account_login, registrations as account_registrations
    from management_portal.hatg.catalog import declaration
    from unittest.mock import Mock
    declaration("CreateProviderAccountLogin").validate_arguments({"account_id": "kimi_sub", "options": {"region": "mainland-cn"}})
    with pytest.raises(Exception):
        declaration("CreateProviderAccountLogin").validate_arguments({"account_id": "kimi_sub", "region": "cn"})
    row = {"provider": "kimi", "kind": "subscription_login"}
    monkeypatch.setattr(account_registrations, "registration", lambda _: row)
    native = Mock(return_value={"session": None, "login_options": {"region": "mainland-cn"}})
    monkeypatch.setattr(login, "login", native)
    inv = SimpleNamespace(argument={"account_id": "kimi_sub", "options": {"region": "mainland-cn"}}.get)
    result = account_login.open_provider_account_login(inv)
    native.assert_called_once_with(row, "open", region="mainland-cn")
    assert result["login_options"]["values"] == {"region": "mainland-cn"}
    row["provider"] = "claude"
    with pytest.raises(login.InstructionError, match="options"):
        account_login.open_provider_account_login(inv)


@pytest.mark.parametrize("status,expected", [(None, "logged_out"), ("unauthenticated", "logged_out"),
    ("authenticated", "logged_in"), ("expired", "login_expired"), ("revoked", "login_expired")])
def test_subscription_monitor_uses_native_auth_not_service_availability(monkeypatch, status, expected):
    from unittest.mock import Mock
    from management_portal.execution.accounts.accounts import ExecutionAccount
    from management_portal.execution.accounts.adapters import KimiAccounts
    from management_portal.execution.accounts.monitor import AccountMonitor
    account = ExecutionAccount("kimi_sub", "kimi", "sub", "account:kimi_sub", kind="subscription_login")
    client = SimpleNamespace(_request=lambda method, path: {"managed_provider": {"status": status} if status else None})
    def control(route, *, for_control):
        assert route == "sub" and for_control is True
        return client
    monkeypatch.setattr(runtime, "client_for_route", control)
    adapter = KimiAccounts.__new__(KimiAccounts)
    accounts = Mock(adapters={"kimi": adapter})
    accounts.accounts.return_value = (account,)
    accounts.observe.side_effect = adapter.observe
    store = Store()
    store.state = "logged_in"  # A stale positive observation must be corrected.
    monitor = AccountMonitor(accounts, Mock(), usage_store=Mock(), login_state_store=store)
    monitor.refresh_account(account)
    assert store.state == expected
    monkeypatch.setattr(runtime, "client_for_route", Mock(side_effect=TimeoutError("unavailable")))
    monitor.refresh_account(account)
    assert store.state == expected  # An unreachable server is not an auth result.
