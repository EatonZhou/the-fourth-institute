from __future__ import annotations

import copy

import pytest

from management_portal.society_service.lineage.port_migration import (
    PortMigrationError,
    rewrite_graph,
    rewrite_lineage,
    rewrite_template,
)
from management_portal.society_service.lineage.program_packet_routing import advance_trigger_traversal
from management_portal.society_service.lineage.program_compilation import compile_program
from management_portal.society_service.lineage import primitives
from management_portal.society_service.lineage import program_packet_routing


def test_lineage_migration_rewrites_all_four_component_kinds_and_is_idempotent():
    lineage = {
        "lineage_id": "lineage_0123456789ab",
        "nodes": [
            {"id": "resident_0123456789ab", "title": "target"},
            {"id": "resident_1123456789ab", "title": "limit target"},
        ],
        "program": {
            "components": [
                {"id": "event_source_0123456789ab", "kind": "event_source", "config": {"event_type": "manual.triggered"}},
                {"id": "filter_0123456789ab", "kind": "filter", "config": {"operator_implementation": "rules", "selection": {"mode": "all", "conditions": [{"from": "packet.message.text", "operator": "contains", "value": "go"}], "order_by": "input", "limit": None}}},
                {"id": "selector_0123456789ab", "kind": "selector", "config": {"operator_implementation": "rules", "branches": [{"id": "go", "match": {"mode": "all", "conditions": [{"from": "packet.key", "operator": "equals", "value": "go"}], "order_by": "input", "limit": None}}]}},
                {"id": "reducer_0123456789ab", "kind": "reducer", "config": {"operator_implementation": "rules", "reduce_strategy": "join", "output_key": "merged"}},
                {"id": "loop_0123456789ab", "kind": "loop", "config": {"max_rounds": 2, "completion": "complete"}},
            ],
            "wires": [
                {"id": "wire_0123456789ab", "kind": "route", "source": "event_source_0123456789ab", "target": "filter_0123456789ab", "config": {}},
                {"id": "wire_1123456789ab", "kind": "route", "source": "filter_0123456789ab", "target": "selector_0123456789ab", "config": {}},
                {"id": "wire_2123456789ab", "kind": "route", "source": "selector_0123456789ab", "source_port": "branch:go", "target": "reducer_0123456789ab", "config": {}},
                {"id": "wire_3123456789ab", "kind": "route", "source": "reducer_0123456789ab", "target": "loop_0123456789ab", "config": {}},
                {"id": "wire_4123456789ab", "kind": "route", "source": "loop_0123456789ab", "source_port": "continue", "target": "resident_0123456789ab", "config": {}},
                {"id": "wire_5123456789ab", "kind": "route", "source": "loop_0123456789ab", "source_port": "stop", "target": "resident_1123456789ab", "config": {}},
            ],
        },
    }
    migrated, report = rewrite_lineage(lineage)
    assert len(report) == 4
    assert not {"loop", "filter", "selector", "reducer"} & {item["kind"] for item in migrated["program"]["components"]}
    wires = migrated["program"]["wires"]
    assert any(wire.get("config", {}).get("valve") for wire in wires)
    assert any(wire.get("config", {}).get("all_arrived") for wire in wires)
    assert any(wire.get("config", {}).get("all_arrived_group") == "reducer_0123456789ab" for wire in wires)
    assert any(wire.get("config", {}).get("max_traversals") == 2 for wire in wires)
    assert any(wire.get("config", {}).get("limit_fallback_for") == "loop_0123456789ab" for wire in wires)
    assert rewrite_lineage(migrated)[1] == []
    compile_program(migrated["program"], migrated["nodes"])


def test_template_migration_converts_leader_source_and_retains_parameter_expression():
    template = {
        "builtin_key": "example",
        "kind": "structure",
        "body": {
            "roles": [{"key": "target", "from": "lineage_leader"}],
            "components": [{"key": "rounds", "kind": "loop", "config": {"max_rounds": "{{param.max_rounds}}"}}],
            "wires": [
                {"key": "in", "kind": "route", "source": "event", "target": "rounds", "config": {}},
                {"key": "continue", "kind": "route", "source": "rounds", "source_port": "continue", "target": "target", "config": {}},
            ],
        },
    }
    migrated, report = rewrite_template(template)
    assert migrated["body"]["roles"][0]["from"] == "target"
    assert report[0]["kind"] == "loop"
    assert any(wire.get("config", {}).get("max_traversals") == "{{param.max_rounds}}" for wire in migrated["body"]["wires"])
    invalid = copy.deepcopy(template)
    invalid["body"]["match"] = [{"key": "target"}]
    with pytest.raises(PortMigrationError, match="match"):
        rewrite_template(invalid)


def test_trigger_source_limit_accepts_n_traversals_then_ends_without_fallback():
    event = primitives.make_event("manual.triggered", correlation="origin-1", payload={"trigger_origin_id": "origin-1"})
    current = event
    for expected in range(1, 4):
        current = advance_trigger_traversal(current, "wire_round", 3, traversal_group="loop_round")
        assert current.payload["trigger_traversals"]["loop_round"] == expected
    assert advance_trigger_traversal(current, "wire_round", 3, traversal_group="loop_round") is None
    another_origin = primitives.make_event("manual.triggered", correlation="origin-2", payload={"trigger_origin_id": "origin-2"})
    fresh = advance_trigger_traversal(another_origin, "wire_round", 3, traversal_group="loop_round")
    assert fresh.payload["trigger_traversals"]["loop_round"] == 1


def test_loop_migration_preserves_same_input_round_and_fallback_sequence():
    maximum = 3
    legacy_round = 0
    legacy_outputs = []
    for _ in range(4):
        if legacy_round >= maximum:
            legacy_outputs.append("stop")
        else:
            legacy_round += 1
            legacy_outputs.append("continue")

    event = primitives.make_event("manual.triggered", correlation="loop-equivalence")
    migrated_event = event
    migrated_outputs = []
    for _ in range(4):
        migrated_event = advance_trigger_traversal(
            migrated_event, "wire_continue", maximum, traversal_group="loop_fixture",
        )
        migrated_outputs.append("stop" if migrated_event is None else "continue")
        if migrated_event is None:
            break
    assert migrated_outputs == legacy_outputs


def test_resident_decision_operator_migration_is_refused_without_mutating_input():
    components = [{"id": "filter_0123456789ab", "kind": "filter", "config": {"operator_implementation": "resident"}}]
    original = copy.deepcopy(components)
    with pytest.raises(PortMigrationError, match="Resident 决策"):
        rewrite_graph(components, [], template=False)
    assert components == original


def test_filter_migration_preserves_same_input_route_selection():
    selection = {"mode": "all", "conditions": [
        {"from": "packet.message.text", "operator": "contains", "value": "go"},
    ], "order_by": "input", "limit": None}
    components = [{"id": "filter_0123456789ab", "kind": "filter",
                   "config": {"operator_implementation": "rules", "selection": selection}}]
    wires = [
        {"id": "wire_0123456789ab", "kind": "route", "source": "resident_0123456789ab",
         "target": "filter_0123456789ab", "config": {}},
        {"id": "wire_1123456789ab", "kind": "route", "source": "filter_0123456789ab",
         "target": "resident_1123456789ab", "config": {}},
    ]
    packets = [primitives.make_packet("default", value).to_dict()
               for value in ("please go", "do not", "go again")]
    # This packet selector is the stable pre-migration rule contract; the
    # migration moves its settings onto the Route without changing selection.
    before = primitives.select_packets(packets, selection)
    _, migrated_wires, _ = rewrite_graph(components, wires)
    outgoing = next(wire for wire in migrated_wires if wire["source"] == "resident_0123456789ab")
    after = program_packet_routing.packets_through_valve(packets, outgoing["config"].get("valve"))
    assert [packet["message"]["text"] for packet in after] == [
        packet["message"]["text"] for packet in before
    ]


@pytest.mark.parametrize("strategy", ["join", "first", "highest_priority"])
def test_reducer_migration_preserves_same_input_packet(strategy):
    config = {"reduce_strategy": strategy, "reduce_separator": " | ", "output_key": "merged"}
    packets = [
        primitives.make_packet("first", "alpha", data={"n": 1}, priority=1).to_dict(),
        primitives.make_packet("second", "beta", data={"n": 2}, priority=4).to_dict(),
    ]
    selected = packets
    if strategy == "highest_priority":
        selected = [max(packets, key=lambda packet: int(packet.get("priority") or 0))]
    elif strategy == "first":
        selected = packets[:1]
    messages = [packet["message"] for packet in selected if packet.get("message")]
    before = primitives.make_packet(
        config["output_key"], config["reduce_separator"].join(
            message["text"] for message in messages if message.get("text")
        ),
        data={"items": [message["data"] for message in messages if message.get("data")]}
        if any(message.get("data") for message in messages) else None,
        content_parts=[part for message in messages for part in message.get("content_parts") or []] or None,
        events=[event for packet in selected for event in packet.get("events") or []],
        priority=max(int(packet.get("priority") or 0) for packet in selected),
        parent_packet_ids=[packet["id"] for packet in packets if packet.get("id")],
    ).to_dict()
    settings = {"strategy": strategy, "separator": config["reduce_separator"],
                "output_key": config["output_key"]}
    after = program_packet_routing.apply_packet_group_settings(packets, settings)
    assert after == before


def test_selector_migration_preserves_same_input_branch_selection():
    branches = [
        {"id": "alpha", "match": {"mode": "all", "conditions": [
            {"from": "packet.key", "operator": "equals", "value": "alpha"},
        ], "order_by": "input", "limit": None}},
        {"id": "beta", "match": {"mode": "all", "conditions": [
            {"from": "packet.key", "operator": "equals", "value": "beta"},
        ], "order_by": "input", "limit": None}},
    ]
    selector_id = "selector_0123456789ab"
    components = [{"id": selector_id, "kind": "selector", "config": {
        "operator_implementation": "rules", "branches": branches,
    }}]
    wires = [
        {"id": "wire_0123456789ab", "kind": "route", "source": "resident_0123456789ab",
         "target": selector_id, "config": {}},
        {"id": "wire_1123456789ab", "kind": "route", "source": selector_id,
         "source_port": "branch:alpha", "target": "resident_1123456789ab", "config": {}},
        {"id": "wire_2123456789ab", "kind": "route", "source": selector_id,
         "source_port": "branch:beta", "target": "resident_2123456789ab", "config": {}},
    ]
    packets = [primitives.make_packet(key, key).to_dict() for key in ("alpha", "beta", "other")]
    before = primitives.route_packets_to_selector_branches(packets, branches)
    _, migrated_wires, _ = rewrite_graph(components, wires)
    target_branches = {"resident_1123456789ab": "branch:alpha",
                       "resident_2123456789ab": "branch:beta"}
    after = {
        target_branches[wire["target"]]: program_packet_routing.packets_through_valve(
            packets, wire["config"].get("valve")
        )
        for wire in migrated_wires
    }
    assert {key: [packet["key"] for packet in value] for key, value in after.items()} == {
        key: [packet["key"] for packet in value] for key, value in before.items()
    }


def test_lineage_migration_fixture_is_idempotent_and_reports_unmappable_work(monkeypatch):
    from management_portal.society_service.lineage import data_definitions, data_runtime, port_migration
    from management_portal.society_service import program_work_storage

    lineage_id = "lineage_0123456789ab"
    component_id = "filter_0123456789ab"
    stored = {
        "lineage_id": lineage_id, "revision": 8,
        "nodes": [{"id": "resident_0123456789ab", "title": "source"},
                  {"id": "resident_1123456789ab", "title": "target"}],
        "program": {
            "components": [
                {"id": component_id, "kind": "filter", "config": {
                    "operator_implementation": "rules", "selection": {"mode": "all", "conditions": [],
                    "order_by": "input", "limit": None},
                }},
                {"id": "effect_0123456789ab", "kind": "effect", "config": {"script": ""}},
            ],
            "wires": [
                {"id": "wire_0123456789ab", "kind": "route", "source": "resident_0123456789ab",
                 "target": component_id, "config": {}},
                {"id": "wire_1123456789ab", "kind": "route", "source": component_id,
                 "target": "resident_1123456789ab", "config": {}},
            ],
        },
    }
    checkpoints = {
        component_id: {"inbox": {"event_1": {"state": "waiting"}}},
        # Existing controls for non-retired graph objects are preserved but
        # are not reported as abandoned operator checkpoints. The genuinely
        # orphaned row is reported even when its checkpoint is empty.
        "effect_0123456789ab": {"paused": True},
        "resident_0123456789ab": {"last_seen": "kept"},
        "filter_aaaaaaaaaaaa": {},
    }

    class Rows:
        def __init__(self, rows):
            self.rows = rows
        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=()):
            if "SELECT DISTINCT n.lineage_id FROM lineage_nodes n" in sql:
                assert "JOIN lineages l ON l.lineage_id=n.lineage_id" in sql
                assert "l.deleted_at IS NULL" in sql
                has_legacy = any(item.get("kind") in port_migration.LEGACY_KINDS
                                 for item in stored["program"]["components"])
                return Rows([{"lineage_id": lineage_id}] if has_legacy else [])
            if "FROM operator_work w JOIN lineages l" in sql:
                assert "n.node_id IS NULL" in sql
                assert "l.deleted_at IS NULL" in sql
                return Rows([
                    {"lineage_id": lineage_id, "operator_id": component_id,
                     "checkpoint_json": copy.deepcopy(checkpoints[component_id])},
                    {"lineage_id": lineage_id, "operator_id": "filter_aaaaaaaaaaaa",
                     "checkpoint_json": copy.deepcopy(checkpoints["filter_aaaaaaaaaaaa"])},
                ])
            raise AssertionError("unexpected migration SQL")

    def save(_connection, _lineage_id, definition):
        nonlocal stored
        stored = copy.deepcopy(definition)
        return set()

    monkeypatch.setattr(data_runtime, "lock_live_lineage", lambda *_: None)
    monkeypatch.setattr(data_definitions, "definition_from_connection", lambda *_: copy.deepcopy(stored))
    monkeypatch.setattr(data_definitions, "write_definition", save)
    monkeypatch.setattr(program_work_storage, "read", lambda *_: {"component_states": copy.deepcopy(checkpoints)})
    connection = Connection()

    report = port_migration.migrate_lineage_rows(connection)
    assert stored["revision"] == 9
    assert not {"loop", "filter", "selector", "reducer"} & {
        item["kind"] for item in stored["program"]["components"]
    }
    migrated_work = report["lineages"][0]["preserved_operator_work"]
    orphan_work = report["orphan_operator_work"]
    assert migrated_work[0]["state"] == "manual_recovery_required"
    assert migrated_work[0]["in_flight"] is True
    assert "不携带可证明的触发来源" in migrated_work[0]["reason"]
    assert orphan_work[0]["state"] == "orphan_preserved"
    assert orphan_work[0]["operator_id"] == "filter_aaaaaaaaaaaa"
    assert orphan_work[0]["checkpoint_fields"] == []
    assert checkpoints[component_id]["inbox"]["event_1"]["state"] == "waiting"
    assert port_migration.migrate_lineage_rows(connection)["lineages"] == []
