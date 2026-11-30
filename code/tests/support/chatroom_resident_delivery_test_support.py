"""Shared test fixtures for chatroom resident delivery."""

from __future__ import annotations
import pytest
from management_portal.features.chatroom import backend as chatroom_backend
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401
from tests.support.permission_test_support import Fact, permissions  # noqa: F401


@pytest.fixture
def chatroom_host(monkeypatch, delivery_resident, permissions):
    monkeypatch.setattr(chatroom_backend, "_portal_users", lambda: [
        {"username": "sample_admin", "status": "active"},
        {"username": "bob", "status": "active"},
    ])
    monkeypatch.setattr(chatroom_backend, "_publish", lambda *args, **kwargs: None)
    # The default template: messaging a Resident needs contributor on it, which
    # sample_admin holds and bob does not; everyone reads it.
    resident_id = delivery_resident["resident_id"]
    permissions.place(Fact("resident", resident_id))
    permissions.grant("sample_admin", resident_id, "@contributor")
