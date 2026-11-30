"""Shared test fixtures for wall02 residual 20260919."""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_option
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.web import http_auth, http_sign_in, web_accounts
from management_portal.permission_system.access.portal_access_control import PortalAccessStore, PortalCredentialStore
from management_portal.identity.portal_passkeys import PortalPasskeyService
from management_portal.identity.portal_two_factor import PortalTwoFactorStore


PASSWORD = "Fixture-only-Passphrase-47!"


@pytest.fixture
def account_boundary(tmp_path, monkeypatch):
    access = PortalAccessStore()
    credentials = PortalCredentialStore()
    for actor in ("CASE-A", "fixture-user", "fixture-peer"):
        access.upsert_user(actor, actor="CASE-A")
        credentials.set_password(actor, PASSWORD)
    factors = PortalTwoFactorStore(tmp_path / "factor.key")
    resets = SimpleNamespace(configured=False, invalidate_user=Mock())
    monkeypatch.setattr(web_accounts, "_PORTAL_ACCESS", access)
    monkeypatch.setattr('management_portal.permission_system.access.portal_access_control.get_portal_access_store', lambda: access)
    monkeypatch.setattr(web_accounts, "_PORTAL_CREDENTIALS", credentials)
    monkeypatch.setattr(web_accounts, "_PORTAL_TWO_FACTOR", factors)
    monkeypatch.setattr(web_accounts, "_PORTAL_PASSWORD_RESETS", resets)
    monkeypatch.setattr(web_accounts, "_PORTAL_PASSKEYS", PortalPasskeyService())
    configure_option("PORTAL_ALLOWED_USERS", ",".join(set()))
    monkeypatch.setattr(http_sign_in, "_TWO_FACTOR_SETUPS", {})
    monkeypatch.setattr(http_sign_in, "_LOGIN_CHALLENGES", {})
    monkeypatch.setattr(http_auth, "_get_session_username", lambda handler: "fixture-user")
    sessions = []
    monkeypatch.setattr(web_accounts, "_issue_session_token", lambda actor: sessions.append(actor) or "synthetic-session")
    return SimpleNamespace(root=tmp_path, access=access, credentials=credentials, factors=factors, resets=resets, sessions=sessions)
