"""Shared test fixtures for d066 mailbox todo resource."""

import pytest
from management_portal import mailbox_todos as todos, permission_system


@pytest.fixture
def active_users(monkeypatch):
    # User registration is a separate owner; these tests exercise Todo storage
    # and authorization with an explicit, mutable role seam.
    monkeypatch.setattr(todos, "_require_active_user", lambda user: None)
    roles = set()
    monkeypatch.setattr(permission_system, "allows_roles",
                        lambda actor, requirements: (actor, tuple(requirements)) in roles)
    return roles
