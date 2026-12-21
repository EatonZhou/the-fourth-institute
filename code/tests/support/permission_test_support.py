"""The PAR permission system running a copy of the default scheme on the test database.

``permissions`` turns the permission system on for one case with an empty
instance; a case places the objects it needs (``place``), makes Users Portal
管理员 and adds entries by hand, then exercises Portal code that asks the
permission port.
"""
from __future__ import annotations

import pytest

from management_portal import permission_system
from management_portal.permission_system.engine.model import DENY, PERMIT, Entry
from management_portal.permission_system.engine.store import new_entry_id
from management_portal.permission_system.facts import Fact, user_fact
from management_portal.permission_system.par import PARPermissions


class Permissions:
    def __init__(self, implementation: PARPermissions) -> None:
        self.implementation = implementation

    @property
    def scheme(self):
        return self.implementation.current()[0]

    @property
    def instance(self):
        return self.implementation.current()[2]

    @property
    def store(self):
        """The Store of the active scheme's instance."""
        return self.implementation.current()[1].store

    def place(self, *facts: Fact) -> None:
        self.instance.sync(facts)

    def users(self, *usernames: str, category: str = "member") -> None:
        """Users of ``category``: a 一般用户 (member) manages every Project, a 实习用户 (intern) only reads them."""
        for username in usernames:
            self.account(username)
            if category != "member":
                permission_system.set_user_category(username, category, actor="test-actor")
        self.place(*(user_fact(username, category=category) for username in usernames))

    @staticmethod
    def account(username: str) -> None:
        """An active account: the User's category lives in its account record."""
        from management_portal.permission_system.categories import accounts

        access = accounts()
        if not access.is_configured(username):
            access.upsert_user(username, actor="test-actor")

    def administrator(self, principal: str, granted: bool = True) -> None:
        """A User joins (or leaves) the Portal 管理员 category; a Resident, which has none, gets the same rights by hand."""
        if principal.startswith("resident_"):
            store = self.store
            with store.transaction() as connection:
                if granted:
                    store.add(connection, [Entry(new_entry_id(), PERMIT, principal, "@actions", "@shared")])
                else:
                    store.delete(connection, where="p_node = %s AND a_node = '@actions' AND r_node = '@shared'",
                                 parameters=(principal,))
            return
        self.account(principal)
        permission_system.set_user_category(principal, "portal_admin" if granted else "member", actor="test-actor")

    def grant(self, principal: str, resource: str, a: str = "@write", *, effect: str = PERMIT) -> Entry:
        """An entry added by hand naming A node ``a`` of the default scheme (``@read``, ``@write``, ``@full``, …)."""
        entry = Entry(new_entry_id(), effect, principal, a, resource)
        store = self.store
        with store.transaction() as connection:
            if not store.add(connection, [entry]):
                entry = store.entries(connection, where="expires_at IS NULL AND effect = %s AND p_node = %s AND a_node = %s"
                                      " AND r_node = %s", parameters=entry.content)[0]
        return entry

    def deny(self, principal: str, resource: str, a: str = "@read") -> Entry:
        return self.grant(principal, resource, a, effect=DENY)

    def holds(self, principal: str, a: str, resource: str) -> bool:
        """Whether the engine permits A node ``a`` on ``resource`` to ``principal``."""
        _scheme, (decision,) = self.implementation._decide(principal, [(a, resource)])
        return decision.allowed


def portal_admin(username: str) -> None:
    """``username`` gets an active account in the Portal 管理员 category (the category lives in the account record)."""
    Permissions.account(username)
    permission_system.set_user_category(username, "portal_admin", actor="portal")


ACTIVE_COPY = "default_copy"


def install_domain_test_backend(monkeypatch):
    """Keep business tests independent of a PAR instance. Policy tests install their real engine."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    stub = Mock(spec=PARPermissions)
    stub.authorize_instruction.return_value = None
    stub.authorize_reads.side_effect = lambda declaration, arguments, context: [None] * len(arguments)
    stub.readable_ids.side_effect = lambda instruction, parameter, ids, **kw: set(ids)
    stub.instruction_requirement.return_value = {"required": False, "requirements": []}
    stub.allows.side_effect = lambda actor, *args: permission_system._signed_in(actor)
    stub.button_decisions.side_effect = lambda actor, calls: (
        permission_system.enforcement_enabled(), [permission_system.allows(actor, name, args) for name, args in calls]
    )
    stub.allows_calls.side_effect = lambda actor, name, arguments: [stub.allows(actor, name, item) for item in arguments]
    stub.element_decisions.side_effect = lambda actor, pairs: [stub.allows_elements(actor, [pair]) for pair in pairs]
    stub.allows_roles.side_effect = stub.allows.side_effect
    stub.allows_elements.side_effect = stub.allows.side_effect
    stub.permitted.side_effect = lambda actor, instruction, parameter, ids, **kw: [
        (key, permission_system._signed_in(actor)) for key in ids
    ]
    stub.sync_resource.return_value = False
    stub.unregister_resources.return_value = []
    stub.users_permitted.return_value = []
    stub.prompt_rule.return_value = "权限由当前方案判定。"
    engine = Mock()
    engine.grants.return_value = (None, SimpleNamespace(entries=[]), {})
    stub.current.return_value = (SimpleNamespace(slots=lambda name: []), engine, None)
    actual = permission_system.active

    def backend(*, read_only=False):
        if permission_system._IMPLEMENTATION is None:
            return stub
        return actual(read_only=read_only)

    monkeypatch.setattr(permission_system, "active", backend)


def enable(monkeypatch) -> Permissions:
    """Turn the permission system on with a copy of the default scheme on an empty instance (inside one isolated case).

    Built-in schemes are read-only, so the active scheme is a copy, as on the Portal (§5.11).
    """
    implementation = PARPermissions()
    implementation.store.install()
    from management_portal.permission_system.scheme.repository import builtin_documents, install_published_builtins
    install_published_builtins(builtin_documents(), store=implementation.store)
    monkeypatch.setattr(permission_system, "_IMPLEMENTATION", implementation)
    implementation.regenerate([], "default")
    implementation.manage("CreatePermissionScheme", {"scheme_id": ACTIVE_COPY, "source_scheme_id": "default"},
                          actor="portal")
    implementation.schemes.activate(ACTIVE_COPY, actor="portal")
    implementation.forget()
    return Permissions(implementation)


@pytest.fixture
def permissions(monkeypatch):
    """The permission system on, running the default scheme on an empty instance."""
    yield enable(monkeypatch)
    permission_system.forget_implementation()


__all__ = ["ACTIVE_COPY", "DENY", "Fact", "PERMIT", "Permissions", "permissions", "user_fact"]


@pytest.fixture(autouse=True)
def installed_permission_store(isolate_portal_databases):
    """Permission owner startup in isolated cases; constructors stay read-only."""
    from management_portal.permission_system.engine.store import Store
    Store().install()
    from management_portal.permission_system.scheme.repository import builtin_documents, install_published_builtins
    install_published_builtins(builtin_documents())
