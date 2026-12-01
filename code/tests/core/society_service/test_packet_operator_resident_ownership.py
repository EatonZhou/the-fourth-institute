"""Executable components are reached by ordinary Program Routes, not special operator identities.

:module: lineage.service
:design: decision_4adcc1ff2f2c
"""

import pytest
from management_portal.society_service.lineage.program_compilation import compile_program
from management_portal.society_service.lineage.program_wires import _WireEnds, _route_ports

RESIDENT = "resident_aaaaaaaaaaaa"
EFFECT = "effect_bbbbbbbbbbbb"

def test_resident_routes_into_component_without_changing_resident_identity():
    program = {"components": [{"id": EFFECT, "kind": "effect", "config": {}}],
               "wires": [{"id": "wire_route", "kind": "route", "source": RESIDENT, "target": EFFECT}]}
    plan = compile_program(program, [{"id": RESIDENT}])
    assert plan["wires"][0]["source"] == RESIDENT
    assert plan["wires"][0]["target"] == EFFECT
    assert plan["wires"][0]["source_port"] == "output"
    assert plan["invoke_routes"]["wire_route"]["target_id"] == EFFECT

def test_routes_reject_removed_executor_conventions_as_non_component_fields():
    ends = _WireEnds(RESIDENT, EFFECT, {"id": RESIDENT}, None, {}, {"id": EFFECT, "kind": "effect"})
    assert _route_ports(ends, "", "") == ("output", "invoke")
    with pytest.raises(ValueError):
        _route_ports(ends, "invoke", "")
