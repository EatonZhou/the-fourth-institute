"""Shared test fixtures for d066 mailbox todo resource."""

import pytest
from management_portal.resources import mailbox_todos as todos; from management_portal import permission_system


@pytest.fixture
def active_users(monkeypatch):
    # User registration is a separate owner; these tests exercise Todo storage
    # and authorization with an explicit, mutable role seam.
    monkeypatch.setattr(todos, "_require_active_user", lambda user: None)
    roles = set()
    from management_portal.permission_system.scheme.repository import builtin_documents
    from management_portal.permission_system.fact_projection import personal_space
    policy = builtin_documents()["default"]

    def holds(actor, requirements):
        action, resource = requirements[0]
        return ((actor, tuple(requirements)) in roles or
                (action == "@read" and (actor, (("@write", resource),)) in roles))

    monkeypatch.setattr(permission_system, "allows_roles", holds)
    from management_portal.permission_system import resource_scopes
    from management_common.principal.principal_core import actor_principal

    from management_portal.resources.providers.mailbox_todo import permission_users

    def allowed(actor, name, args):
        identifier = resource_scopes.resource_id(name, args)
        owners = permission_users([identifier]) if identifier else {}
        try:
            requests = resource_scopes.requests(name, args, actor, owners, [],
                                                 actions=policy["mailbox_todo_actions"], scope=policy["mailbox_todo_scope"])
        except (LookupError, PermissionError):
            return False
        return all(req.action == "@free" or personal_space(actor_principal(actor).id) == req.resource or
                   permission_system.allows_roles(actor, [(req.action, req.resource)]) for req in requests)
    monkeypatch.setattr(permission_system, "allows", allowed)
    return roles
