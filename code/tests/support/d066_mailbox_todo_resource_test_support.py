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

    def allowed(actor, name, args):
        try:
            build = resource_scopes.bind(name, [args], actor, policy, lambda _args: [])
            requests = build(args)
        except (LookupError, PermissionError):
            return False
        return all(req.action == "@free" or personal_space(actor_principal(actor).id) == req.resource or
                   permission_system.allows_roles(actor, [(req.action, req.resource)]) for req in requests)
    monkeypatch.setattr(permission_system, "allows", allowed)
    return roles
