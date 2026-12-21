"""Session identity reads feature page permissions without loading tool runtimes.

:module: platform.core
"""
from tests.support.security_http_support import session_request
from types import SimpleNamespace

import pytest

from management_portal import permission_system; from management_portal.features import registry as portal_features
from management_portal.web.http_portal_session import PortalSessionHttp


@pytest.mark.parametrize("installed", [True, False])
def test_me_does_not_import_tool_implementations(monkeypatch, installed):
    telepus = next(feature for feature in portal_features.FEATURES if feature.key == "telepus")
    monkeypatch.setattr(portal_features, "FEATURES", (telepus,) if installed else ())
    portal_features.contributions.cache_clear()
    original_import = portal_features.importlib.import_module

    def import_page_contract(name, *args, **kwargs):
        if name in {'management_portal.features.telepus.tools', 'management_portal.resources.tool_gateway'}:
            raise AssertionError("session identity must not import tool implementations")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(portal_features.importlib, "import_module", import_page_contract)
    checked = {}

    def buttons(actor, calls):
        assert actor == "alice" and not checked
        checked.update(calls)
        return True, [name == "GetTelepusStatus" for name, _ in calls]

    monkeypatch.setattr(permission_system, "button_decisions", buttons)
    monkeypatch.setattr(permission_system, "user_category", lambda actor: "member")
    monkeypatch.setattr('management_portal.web.http_responses._serve_json', lambda request, status, payload: (status, payload))
    monkeypatch.setattr('management_portal.web.web_accounts._PORTAL_ACCESS', SimpleNamespace(user=lambda actor: {'status': 'active'}))
    monkeypatch.setattr('management_portal.identity.user_avatar.get_user_avatar', lambda actor: '')
    monkeypatch.setattr('management_portal.web.http_instance.deployment', lambda: 'dev')
    monkeypatch.setattr('management_portal.web.http_instance.build_id', lambda: 'test')
    monkeypatch.setattr('management_portal.web.user_preferences._portal_user_preferences', lambda actor: {})
    monkeypatch.setattr("management_portal.web.personal_ama.provision_session", lambda actor: None)
    session = PortalSessionHttp()
    try:
        status, payload = session.me(session_request('alice'), None, None)
        assert status == 200 and payload["username"] == "alice"
        flags = payload["access"]["allows"]
        if installed:
            assert flags["GetTelepusStatus"] is True
            assert flags["SetTelepusEnabled"] is False
            assert checked["SetTelepusEnabled"] == {"enabled": True}
        else:
            assert "GetTelepusStatus" not in flags and "SetTelepusEnabled" not in flags
    finally:
        portal_features.contributions.cache_clear()
