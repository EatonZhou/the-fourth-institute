"""Shared test fixtures for family workflow bindings."""

from copy import deepcopy
import pytest
from management_portal.hatg import isa_client
from management_portal.society_service.workflow.lineage_workflows import WorkflowBindings
from tests.support.isa_test_support import ACTOR
from tests.support.family_familize_test_support import charters  # noqa: F401 - fixture
from tests.support.lineage_lifecycle_test_support import lineage


NAME = "tau:module"


PROMPT = "Verify the assigned module without starting another Campaign."


@pytest.fixture
def workflows(lineage, charters, monkeypatch):
    """Use real ISA handlers, graph storage and PostgreSQL binding storage."""
    calls = []
    original = isa_client.call

    def tracked(actor, instruction, arguments=None, **options):
        assert instruction != "TriggerEvent", "install/follow must not execute a workflow"
        calls.append(instruction)
        return original(actor, instruction, arguments, **options)

    monkeypatch.setattr(isa_client, "call", tracked)
    return WorkflowBindings(), calls


def install(bindings, lineage_id, resident_id):
    return bindings.install(actor=ACTOR, lineage_id=lineage_id, resident_id=resident_id,
                            name=NAME, title="Module verification", prompt=PROMPT)


def flow_objects(view, state):
    """Compare business identity and contracts, independent of layout/runtime views."""
    components = {c["id"]: {k: c[k] for k in ("id", "kind", "config")}
                  for c in view["program"]["components"] if c["id"] in state["steps"].values()}
    wires = {w["id"]: w for w in view["program"]["wires"]
             if w["id"] in state["steps"].values()}
    return deepcopy({"components": components, "wires": wires})


def target_of(view, wire_id):
    return next(w["target"] for w in view["program"]["wires"] if w["id"] == wire_id)
