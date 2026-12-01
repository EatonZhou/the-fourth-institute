"""Port-era loop behavior: cycles are ordinary bounded Routes, not operator state.

:module: operations.runtime
"""

import pytest
from management_portal.society_service.lineage.primitives import make_event
from management_portal.society_service.lineage.program_packet_routing import advance_trigger_traversal
from management_portal.society_service.lineage.program_wires import _WireEnds, _route_delivery_config


def test_route_cycle_carries_per_trigger_count_and_stops_at_bound():
    event = make_event("manual.triggered", correlation="cycle-1")
    first = advance_trigger_traversal(event, "wire_cycle", 2)
    second = advance_trigger_traversal(first, "wire_cycle", 2)
    assert first.payload["trigger_origin_id"] == event.id
    assert second.payload["trigger_traversals"]["wire_cycle"] == 2
    assert advance_trigger_traversal(second, "wire_cycle", 2) is None


def test_traversal_group_shares_a_cap_across_cycle_wires():
    event = make_event("manual.triggered", correlation="cycle-group")
    one = advance_trigger_traversal(event, "wire_a", 1, traversal_group="cycle")
    assert advance_trigger_traversal(one, "wire_b", 1, traversal_group="cycle") is None


def test_route_cycle_cap_has_current_route_contract_bounds():
    ends = _WireEnds("resident_aaaaaaaaaaaa", "resident_bbbbbbbbbbbb", {"id":"resident_aaaaaaaaaaaa"}, {"id":"resident_bbbbbbbbbbbb"}, {}, {})
    assert _route_delivery_config({"max_traversals": 1000}, ends)["max_traversals"] == 1000
    with pytest.raises(ValueError):
        _route_delivery_config({"max_traversals": 1001}, ends)
