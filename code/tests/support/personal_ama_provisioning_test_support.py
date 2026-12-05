"""Shared test fixtures for personal ama provisioning."""

from __future__ import annotations
import pytest


@pytest.fixture
def ui_state(monkeypatch, tmp_path):
    from management_portal.identity import presentation_store as portal_ui_state

    store = portal_ui_state.PortalUIStateStore()
    monkeypatch.setattr(portal_ui_state, "get_portal_ui_state_store", lambda: store)
    return store
