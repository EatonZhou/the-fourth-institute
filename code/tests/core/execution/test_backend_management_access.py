"""
:module: platform.core
"""
from tests.support.security_http_support import session_request
from types import SimpleNamespace
import pytest

from management_portal.web.http_portal_session import PortalSessionHttp


@pytest.mark.parametrize(("platform", "antigravity_kinds"), [
    ("darwin", ["subscription_login"]),
    ("linux", ["subscription_login"]),
    ("win32", ["subscription_login"]),
    ("freebsd", []),
])
def test_provider_catalog_does_not_probe_runtime(monkeypatch, platform, antigravity_kinds):
    """新增账号只读接入目录，运行程序不可用或很慢时仍能选择 Provider。

    :design: decision_7956d7cb4bde
    """
    from management_portal.execution.accounts import registrations as account_registrations; from management_portal.execution import isa; from management_portal.execution.providers import updates as provider_updates
    from management_portal.execution.providers import kimi_code_server
    from management_common import antigravity_platform

    def unexpected(*args, **kwargs):
        raise AssertionError("catalog lookup must not inspect installed runtimes")

    monkeypatch.setattr(account_registrations, "registrations", lambda: [])
    monkeypatch.setattr(antigravity_platform, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(antigravity_platform, "identify_host", lambda: {"architecture": "aarch64"})
    monkeypatch.setattr(kimi_code_server, "service_configured", lambda: False)
    monkeypatch.setattr(provider_updates, "provider_runtime_status", unexpected)
    monkeypatch.setattr(provider_updates, "preparation_status", unexpected)
    result = isa.list_providers(SimpleNamespace(argument={"include_runtime": False, "refresh": True}.get))
    providers = {p["provider"]: p for p in result["providers"]}
    assert "subscription_login" in providers["codex"]["kinds"]
    assert "service" not in providers["kimi"]["kinds"]
    assert providers["provider_api"]["kinds"] == ["api_profile"]
    assert providers["antigravity"]["kinds"] == antigravity_kinds
    assert all("runtime" not in p and "preparation" not in p for p in providers.values())
    observations = []
    monkeypatch.setattr(provider_updates, "provider_runtime_status",
                        lambda **kwargs: observations.append(kwargs) or {"codex": {"installed_version": "fixture"}})
    monkeypatch.setattr(provider_updates, "preparation_status", lambda provider: {"status": "ready"})
    full = isa.list_providers(SimpleNamespace(argument={"refresh": True}.get))["providers"]
    assert observations == [{"refresh": True}]
    assert next(p for p in full if p["provider"] == "codex")["runtime"]["installed_version"] == "fixture"
    assert all(p["preparation"]["status"] == "ready" for p in full)


@pytest.mark.parametrize("register", [False, True])
@pytest.mark.parametrize("site", [None, "BrowseProviderAccountDirectories", "UpdateBackendRole"])
def test_backend_viewer_identity_exposes_read_flags_without_management_write(monkeypatch, register, site):
    """AI Backend 共享查看者可以发现管理入口，且不获得运维写权限。

    能否管理某个账号或模型 API 由它所属的 AI 接入决定，随账号列表逐项返回，不在会话级标志里。

    :module: execution.providers
    :design: decision_7956d7cb4bde
    :aspects: behavior
    """
    from management_portal import permission_system

    permitted = {"ListProviders", "ListProviderAccounts"}
    if register:
        permitted.add("RegisterProviderAccount")
    if site:
        permitted.add(site)
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, arguments=None: instruction in permitted)
    monkeypatch.setattr(permission_system, "user_category", lambda actor: "member")
    monkeypatch.setattr(permission_system, "mode", lambda: "par")
    monkeypatch.setattr('management_portal.web.http_responses._serve_json', lambda request, status, payload: payload)
    monkeypatch.setattr('management_portal.web.web_accounts._PORTAL_ACCESS', SimpleNamespace(user=lambda actor: {}))
    monkeypatch.setattr('management_portal.identity.user_avatar.get_user_avatar', lambda actor: None)
    monkeypatch.setattr('management_portal.web.http_instance.deployment', lambda: 'dev')
    monkeypatch.setattr('management_portal.web.http_instance.build_id', lambda: '')
    monkeypatch.setattr('management_portal.web.user_preferences._portal_user_preferences', lambda actor: {})
    monkeypatch.setattr("management_portal.web.personal_ama.provision_session", lambda actor: None)
    http = PortalSessionHttp()
    flags = http.me(session_request('backend_viewer'), None, "")["access"]["allows"]
    assert flags["ListProviders"] is True
    assert flags["ListProviderAccounts"] is True
    assert flags["CreateUser"] is False
    assert flags["RegisterProviderAccount"] is register
    assert flags["BrowseProviderAccountDirectories"] is (site == "BrowseProviderAccountDirectories")
    assert flags["UpdateBackendRole"] is (site == "UpdateBackendRole")
    assert not {"UpdateProviderAccount", "DeleteProviderAccount", "DeleteModelApi"} & set(flags)
