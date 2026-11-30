"""Shared test fixtures for telepus binding and failure notifications."""

from types import SimpleNamespace
import pytest
from management_portal.permission_system.access import portal_access_control
from management_portal.resources.service import ResourceService
from management_portal.features.telepus import watchboard as telepus


@pytest.fixture
def contacts(monkeypatch):
    users = [dict(username=name, configured=True, status='active') for name in ('alice', 'bob')]
    access = SimpleNamespace(
        user=lambda name: next((user for user in users if user['username'].casefold() == name.casefold()),
                               dict(username=name, configured=False, status='active')),
        list_users=lambda: users,
        snapshot=lambda: {'users': {user['username']: user for user in users}},
        is_active=lambda name: any(user['username'] == name and user['status'] == 'active' for user in users),
    )
    monkeypatch.setattr(portal_access_control, 'get_portal_access_store', lambda: access)
    monkeypatch.setattr(telepus, 'get_portal_access_store', lambda: access)
    def execute(actor, **arguments):
        return telepus.act(SimpleNamespace(actor=actor), 'save', arguments)
    return SimpleNamespace(read=telepus._read_telepus_telegram_user_contacts, execute=execute, users=users,
                           service=ResourceService())
