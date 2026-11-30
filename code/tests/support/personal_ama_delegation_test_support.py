"""Shared test fixtures for personal ama delegation."""

from __future__ import annotations
import pytest
from management_portal.permission_system import personal_ama, temporary
from tests.support.permission_test_support import Fact, permissions  # noqa: F401


LINEAGE = "lineage_aaaaaaaaaaaa"


AMA = "resident_aaaaaaaaaaaa"


OTHER_AMA = "resident_bbbbbbbbbbbb"


WORKSPACE = "workspace_aaaaaaaaaaaa"


CALLER = "resident_cccccccccccc"


OTHER_CALLER = "resident_dddddddddddd"


OWNER_AMA = "resident_eeeeeeeeeeee"


RECIPIENT_AMA = "resident_ffffffffffff"


@pytest.fixture
def world(permissions, monkeypatch):
    representatives = {OWNER_AMA: "owner", RECIPIENT_AMA: "recipient"}
    monkeypatch.setattr(personal_ama, "owner_of", lambda p: representatives.get(p, ""))
    monkeypatch.setattr(personal_ama, "owners_of", lambda ps: {p: representatives[p] for p in ps if p in representatives})
    permissions.users("owner", "recipient", "stranger", "admin", category="intern")
    permissions.place(
        Fact("lineage", LINEAGE, {"personal_space": "personal_space:owner", "user": "owner"}),
        Fact("resident", AMA, {"lineage": LINEAGE}),
        Fact("resident", OTHER_AMA, {"lineage": LINEAGE}),
        Fact("workspace", WORKSPACE, {"resident": AMA}),
        Fact("project", "Team"),
        *(Fact("resident", p, {"project": "Team"}) for p in (CALLER, OTHER_CALLER, OWNER_AMA, RECIPIENT_AMA)),
    )
    # The test controls grants independently of how a deployed scheme places AMA objects.
    permissions.grant("owner", LINEAGE, "@admin")
    return permissions


def lend(world, *, resource=AMA, a="@viewer", issuer="owner", recipient=CALLER, **kwargs):
    scheme, engine, _instance = world.implementation.current()
    return temporary.issue(engine, scheme, issuer=issuer, recipient=recipient, a=a, resource=resource, **kwargs)
