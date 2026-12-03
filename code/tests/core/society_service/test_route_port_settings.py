from __future__ import annotations

import pytest

from management_portal.society_service.lineage import primitives
from management_portal.society_service.lineage.program_packet_routing import advance_trigger_traversal, packets_for_output_port, packets_through_valve
from management_portal.society_service.lineage.program_wires import _WireEnds, _route_delivery_config


def _ends():
    return _WireEnds("effect_source", "resident_target", None, {"id": "resident_target"}, {}, {})


def test_route_valve_normalizes_bounded_all_any_rules():
    value = _route_delivery_config(
        {
            "valve": {
                "mode": "any",
                "conditions": [
                    {"from": "packet.message.text", "operator": "contains", "value": "ready"}
                ],
            },
            "max_traversals": 1000,
        },
        _ends(),
    )
    assert value["valve"]["mode"] == "any"
    assert value["max_traversals"] == 1000


def test_route_valve_filters_packets_in_input_order_and_enforces_bounds():
    packets = [
        primitives.make_packet("a", "ready to ship").to_dict(),
        primitives.make_packet("b", "still drafting").to_dict(),
    ]
    selected = packets_through_valve(
        packets,
        {
            "mode": "all",
            "conditions": [
                {"from": "packet.message.text", "operator": "contains", "value": "ready"}
            ],
        },
    )
    assert [packet["key"] for packet in selected] == ["a"]
    with pytest.raises(ValueError, match="最多包含 16"):
        _route_delivery_config(
            {"valve": {"mode": "all", "conditions": [{}] * 17}}, _ends()
        )
    with pytest.raises(ValueError, match="1 至 1000"):
        _route_delivery_config({"max_traversals": 1001}, _ends())


def test_output_port_selects_the_packet_key_and_all_arrived_is_a_wire_setting():
    packets = [
        primitives.make_packet("approve", "yes").to_dict(),
        primitives.make_packet("reject", "no").to_dict(),
    ]
    assert [packet["key"] for packet in packets_for_output_port(packets, "output:approve")] == ["approve"]
    assert len(packets_for_output_port(packets, "output")) == 2
    assert _route_delivery_config({"all_arrived": True}, _ends())["all_arrived"] is True


def test_max_traversals_is_counted_per_trigger_event_and_stops_without_fallback():
    event = primitives.make_event(
        "manual.triggered", correlation="origin-1", payload={"trigger_origin_id": "origin-1"}
    )
    first = advance_trigger_traversal(event, "wire_repeat", 1)
    assert first.payload["trigger_traversals"] == {"wire_repeat": 1}
    assert first.payload["trigger_origin_id"] == "origin-1"
    assert advance_trigger_traversal(first, "wire_repeat", 1) is None


def test_structure_templates_reject_rewrite_and_legacy_role_sources():
    from management_portal.society_service.templates.kinds import get

    template = {
        "kind": "structure",
        "title": "target only",
        "parameters": [],
        "body": {
            "roles": [{"key": "target", "from": "target"}],
            "components": [],
            "wires": [],
            "match": [],
            "function_block": False,
        },
    }
    with pytest.raises(ValueError, match="已有元素或改写规则"):
        get("structure").normalize(template)
    template["body"].pop("match")
    template["body"]["roles"][0]["from"] = "lineage_leader"
    with pytest.raises(ValueError, match="未知角色来源"):
        get("structure").normalize(template)


def test_trigger_origin_counters_are_inherited_by_resident_output(monkeypatch):
    from contextlib import contextmanager
    from management_portal.society_service.graph import paths

    class Connection:
        def execute(self, sql, params):
            assert "trigger_path_steps" in sql
            assert params == ("resident_0123456789ab", "message_1", "lineage_0123456789ab")
            payload = {
                "payload": {
                    "trigger_origin_id": "origin_1",
                    "trigger_traversals": {"wire_route": 3},
                }
            }
            return type("Result", (), {"fetchone": lambda self: {"input_json": payload}})()

    class Database:
        @contextmanager
        def transaction(self):
            yield Connection()

    store = type("Store", (), {"database": Database()})()
    monkeypatch.setattr(paths, "data_store", lambda: store)
    inherited = paths.trigger_context_for_resident_input(
        "lineage_0123456789ab", "resident_0123456789ab", "message_1"
    )
    assert inherited == {
        "trigger_origin_id": "origin_1",
        "trigger_traversals": {"wire_route": 3},
    }


def test_trigger_origin_counters_are_persisted_on_path_input(monkeypatch):
    from contextlib import contextmanager
    from management_portal.society_service.graph import paths
    from management_portal.society_service.lineage.primitives import normalize_event

    class Connection:
        def execute(self, sql, params):
            assert "jsonb_set" in sql and "trigger_paths" in sql
            assert params == ("lineage_0123456789ab", "path_1", '"origin_1"', '"path_1"', '{"wire_route": 3}')

    class Database:
        @contextmanager
        def transaction(self):
            yield Connection()

    store = type("Store", (), {"database": Database()})()
    monkeypatch.setattr(paths, "data_store", lambda: store)
    event = normalize_event({
        "id": "event_1",
        "type": "resident.work_finished",
        "payload": {
            "trigger_path_id": "path_1",
            "trigger_origin_id": "origin_1",
            "trigger_traversals": {"wire_route": 3},
        },
    })
    paths.persist_trigger_context("lineage_0123456789ab", event)
