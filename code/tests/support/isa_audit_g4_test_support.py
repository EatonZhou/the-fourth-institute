"""Shared test fixtures for isa audit g4."""

import pytest
from tests.support.lineage_primitives_test_support import ACTOR, WORK_A, WORK_B, _worker
from tests.support import society_service_test_support as support


@pytest.fixture(autouse=True)
def registered_members(monkeypatch):
    support.install_registered_lineage_members(monkeypatch)


def make_lineage(components=None, wires=None):
    return support.create_lineage_with_resident_members({
        "title": "G4 audit",
        "nodes": [_worker(WORK_A), _worker(WORK_B)],
        "program": {"components": components or [], "wires": wires or []},
    }, ACTOR)


def source(config=None, source_id="event_source_start"):
    return {"id": source_id, "kind": "event_source", "config": config or {"event_type": "manual.triggered"}}


def event_wire(config=None):
    return {"id": "wire_start", "kind": "route", "source": "event_source_start",
            "source_port": "output", "target": WORK_A, "target_port": "invoke", "config": config or {}}
