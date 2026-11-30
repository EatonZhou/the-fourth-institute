"""Shared test fixtures for workbench projections."""

import pytest
from management_portal.workbench_projections import service
from management_portal.workbench_projections.store import Store
from tests.cases.permission_test_support import Fact
from tests.cases.workbench_support import bind_resource_service


@pytest.fixture
def resources(store, tmp_path, monkeypatch):
    return bind_resource_service(store, tmp_path, monkeypatch)


APP = "workbench_111111111111"


LINEAGE = "lineage_111111111111"


RESIDENT = "resident_111111111111"


@pytest.fixture
def store():
    result = Store()
    result.create(APP, {"title": "试验台", "bindings": {"main": {"lineage_id": LINEAGE, "residents": {"coordinator": RESIDENT}}}, "html": "<h1>第一版</h1>"}, "alice")
    return result


def place_workbenches(permissions, *app_ids, creator="alice"):
    """Turn the permission system on for workbenches of a Lineage in the Project ``creator`` made (so ``creator`` manages them).

    Both Users are 实习用户: a 一般用户 would manage every Project anyway.
    """
    permissions.users("alice", "bob", category="intern")
    permissions.place(Fact("project", "WorkbenchProject", creator=creator), Fact("lineage", LINEAGE, {"project": "WorkbenchProject"}),
                      *(Fact("workbench", app_id, {"lineage": LINEAGE}, creator=creator) for app_id in app_ids or (APP,)))


def fake_team(monkeypatch, nodes, *, create=None, reads=None):
    """Graph reads and Resident creation the Workbench service performs."""
    from types import SimpleNamespace

    from management_portal import society_service

    def graph(actor, lineage_id):
        if reads is not None:
            reads.append(lineage_id)
        return {"lineage_id": lineage_id, "nodes": list(nodes), "revision": len(nodes), "program": {"components": []}}

    def refuse(*args, **kwargs):
        raise AssertionError("no Resident may be created")

    monkeypatch.setattr(service, "lineage_graph", graph)
    monkeypatch.setattr(society_service, "get_society_service", lambda: SimpleNamespace(
        lineage=SimpleNamespace(create_lineage_resident=create or refuse)))
