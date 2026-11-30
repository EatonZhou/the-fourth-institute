"""Permission-only change feed for the Paper catalogue.

:module: platform.core
"""
import json
import time

import pytest

from management_portal import permission_system
from management_portal.permission_system.engine.model import DENY, Entry
from management_portal.permission_system.engine.store import new_entry_id
from management_portal.permission_system.paper_catalog import PAGE_SIZE
from management_portal.resources.access import ResourceAccessPolicy
from tests.support.permission_test_support import Fact, permissions  # noqa: F401

PAPER = "paper_000000000001"
RESIDENT = "resident_111111111111"
USER = "bob"


@pytest.fixture(autouse=True)
def install_catalog_permissions():
    permission_system.install_storage()


def poll(previous=None, actor=USER):
    cursor = json.loads(json.dumps(previous["cursor"])) if previous else None
    return permission_system.paper_catalog_access(actor, cursor)


def setup(permissions):
    permissions.users(USER, "alice")
    permissions.place(Fact("paper", PAPER), Fact("resident", RESIDENT))
    assert ResourceAccessPolicy().readable_ids([PAPER], actor=USER) == {PAPER}
    baseline = poll()
    assert baseline["reset"] and baseline["ids"] == []
    return baseline


def delete(permissions, grant):
    with permissions.store.transaction() as connection:
        permissions.store.delete(connection, where="entry_id = %s", parameters=(grant.entry_id,))


def test_exact_grant_and_unrelated_edits(permissions):
    baseline = setup(permissions)
    permissions.deny(USER, RESIDENT)
    permissions.deny("alice", PAPER)
    permissions.deny(USER, PAPER, "@editor")
    idle = poll(baseline)
    assert not idle["reset"] and not idle["more"] and idle["ids"] == []
    deny = permissions.deny(USER, PAPER)
    denied = poll(idle)
    assert denied["ids"] == [PAPER] and not denied["reset"]
    assert ResourceAccessPolicy().readable_ids(denied["ids"], actor=USER) == set()
    delete(permissions, deny)
    restored = poll(denied)
    assert restored["ids"] == [PAPER] and not restored["reset"]
    assert ResourceAccessPolicy().readable_ids(restored["ids"], actor=USER) == {PAPER}
    assert poll(restored)["ids"] == []


def test_expiration_before_cleanup_and_disabled_grant(permissions, monkeypatch):
    baseline = setup(permissions)
    engine = permissions.implementation.current()[1]
    clock = int(time.time())
    monkeypatch.setattr(engine, "clock", lambda: clock)
    deny = Entry(new_entry_id(), DENY, USER, "@viewer", PAPER, disabled=True, expires_at=clock + 60)
    with permissions.store.transaction() as connection:
        permissions.store.add(connection, [deny])
    idle = poll(baseline)
    assert idle["ids"] == []
    # Task credential activation updates this table directly.
    with permissions.store.transaction() as connection:
        permissions.store.execute(connection, "UPDATE {s}.scheme_entries SET disabled = FALSE WHERE entry_id = %s",
                                  (deny.entry_id,))
        permissions.store.bump(connection)
    activated = poll(idle)
    assert activated["ids"] == [PAPER] and not activated["reset"]
    assert ResourceAccessPolicy().readable_ids([PAPER], actor=USER) == set()
    clock += 60
    expired = poll(activated)
    assert expired["ids"] == [PAPER] and not expired["reset"]
    assert ResourceAccessPolicy().readable_ids([PAPER], actor=USER) == {PAPER}
    assert poll(expired)["ids"] == []
    with permissions.store.read() as connection:
        assert permissions.store.count(connection, where="entry_id = %s", parameters=(deny.entry_id,)) == 1


def test_project_scope_pages_papers_and_path_moves(permissions):
    baseline = setup(permissions)
    project = "TestProject"
    papers = {f"paper_{number:012x}" for number in range(2, PAGE_SIZE + 5)}
    permissions.place(Fact("project", project), *(Fact("paper", paper, {"project": project}) for paper in papers))
    for _ in range(2):
        baseline = poll(baseline)
    assert not baseline["more"]
    permissions.deny(USER, project)
    seen = set()
    for _ in range(2):
        baseline = poll(baseline)
        assert not baseline["reset"] and 0 < len(baseline["ids"]) <= PAGE_SIZE
        assert not seen.intersection(baseline["ids"])
        seen.update(baseline["ids"])
    assert seen == papers and not baseline["more"]
    assert ResourceAccessPolicy().readable_ids(papers | {PAPER}, actor=USER) == {PAPER}
    moved = sorted(papers)[0]
    permissions.place(Fact("paper", moved))
    page = poll(baseline)
    assert page["ids"] == [moved] and not page["reset"]
    assert ResourceAccessPolicy().readable_ids(page["ids"], actor=USER) == {moved}


def test_global_scope_and_mode_switch_reset(permissions, monkeypatch):
    baseline = setup(permissions)
    permissions.deny(USER, "@shared")
    reset = poll(baseline)
    assert reset["reset"] and reset["ids"] == []
    assert not poll(reset)["reset"]
    monkeypatch.setattr(permission_system, "configured_mode", lambda: permission_system.OPEN)
    opened = poll(reset)
    assert opened["reset"] and opened["ids"] == []
    assert not poll(opened)["reset"]
    monkeypatch.setattr(permission_system, "configured_mode", lambda: permission_system.PAR)
    assert poll(opened)["reset"]


def test_grant_move_rollback_and_scheme_switch(permissions):
    baseline = setup(permissions)
    second = "paper_000000000002"
    permissions.place(Fact("paper", second))
    old = permissions.deny(USER, PAPER)
    denied = poll(baseline)
    with pytest.raises(RuntimeError, match="rollback"):
        with permissions.store.transaction() as connection:
            permissions.store.delete(connection, where="entry_id = %s", parameters=(old.entry_id,))
            raise RuntimeError("rollback")
    idle = poll(denied)
    assert idle["ids"] == [] and not idle["reset"]
    with permissions.store.transaction() as connection:
        permissions.store.update(connection, old.entry_id, expected_version=old.version,
                                 effect=DENY, p=USER, a="@viewer", r=second, disabled=False)
    moved = poll(idle)
    assert set(moved["ids"]) == {PAPER, second} and not moved["reset"]
    assert ResourceAccessPolicy().readable_ids(moved["ids"], actor=USER) == {PAPER}
    permissions.implementation.schemes.activate("default", actor="portal")
    assert poll(moved)["reset"]
