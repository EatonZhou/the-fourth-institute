"""Shared test fixtures for portal security repair wave1."""

from __future__ import annotations
from pathlib import Path
import pytest
from management_portal.web import web_accounts
from management_portal.permission_system.access.portal_access_control import PortalAccessStore


def _configure_portal_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    access: PortalAccessStore,
) -> Path:
    key_path = tmp_path / "session.key"
    key_path.write_bytes(b"test-portal-session-signing-key-32-bytes")
    monkeypatch.setattr(web_accounts, "_SESSION_SIGNING_KEY_PATH", key_path)
    monkeypatch.setattr(web_accounts, "_PORTAL_ACCESS", access)
    monkeypatch.setattr(web_accounts, "_SESSION_AUTHORITY", None)
    monkeypatch.setattr(web_accounts, "_SESSION_AUTHORITY_CONFIG", None)
    return key_path
