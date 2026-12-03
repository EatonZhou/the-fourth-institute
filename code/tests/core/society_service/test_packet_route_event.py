from management_portal.society_service.lineage import primitives, program_execution, program_packet_routing
from management_portal.society_service.lineage.program_wires import _WireEnds, _route_ports
from management_portal.society_service.graph import paths as trigger_paths


def test_family_packets_use_immutable_dispatch_context(monkeypatch):
    event = primitives.make_event("manual.triggered", correlation="router-regression")
    packets = [{"id": "packet_one"}]
    seen = []
    saved = []
    batch = program_packet_routing.PacketWireBatch
    batches = [batch("wire_normal", "effect_inbox", "effect", {}, {}, packets),
               batch("wire_once", "effect_inbox", "effect", {}, {"max_traversals": 1}, packets),
               batch("wire_once", "effect_inbox", "effect", {}, {"max_traversals": 1}, packets)]
    monkeypatch.setattr(program_packet_routing, "iter_packet_batches", lambda *args: iter(batches))
    monkeypatch.setattr(program_execution.trigger_paths, "persist_trigger_context",
                        lambda lineage_id, current: saved.append(current))
    def deliver(dispatch, route, packet):
        seen.append((route.wire_id, dispatch.event))
        return {"status": "completed"}
    monkeypatch.setattr(program_execution._PacketDispatch, "to_invoke_target", deliver)
    result = program_execution.dispatch_program_packets(
        {"lineage_id": "lineage_fixture"}, {}, "effect_origin", event, packets, "resident_fixture",
        packet_wires=[], ports=None,
    )
    assert [r["status"] for r in result["deliveries"]] == ["completed", "completed", "dropped"]
    assert result["deliveries"][-1]["reason"] == "max_traversals_reached"
    assert seen[0] == ("wire_normal", event)
    assert seen[1][1].payload["trigger_traversals"] == {"wire_once": 1}
    assert "trigger_traversals" not in event.payload
    assert saved == [seen[1][1]]


def test_all_arrived_freezes_same_dispatch_group_and_invokes_target_once(monkeypatch):
    event = primitives.make_event("manual.triggered", correlation="joined-regression")
    packet = primitives.make_packet("candidate", "approved").to_dict()
    batch = program_packet_routing.PacketWireBatch
    batches = [
        batch("wire_empty", "resident_target", "agent", {},
              {"all_arrived": True, "all_arrived_group": "reducer_group"}, []),
        batch("wire_packet", "resident_target", "agent", {},
              {"all_arrived": True, "all_arrived_group": "reducer_group"}, [packet]),
    ]
    monkeypatch.setattr(program_packet_routing, "iter_packet_batches", lambda *args: iter(batches))
    invocations = []

    def deliver(dispatch, route, packets):
        invocations.append((route.wire_id, packets))
        return {"status": "completed", "target_id": route.target_id}

    monkeypatch.setattr(program_execution._PacketDispatch, "to_invoke_target_group", deliver)
    result = program_execution.dispatch_program_packets(
        {"lineage_id": "lineage_fixture"}, {}, "resident_source", event,
        [packet], "resident_fixture", packet_wires=[], ports=None,
    )

    assert len(invocations) == 1
    assert invocations[0][0] == "wire_packet"
    assert invocations[0][1] == [packet]
    assert result["deliveries"][0]["wire_ids"] == ["wire_empty", "wire_packet"]


def test_effect_output_named_port_emits_selected_packet_value():
    event = primitives.make_event(
        "effect.succeeded", correlation="effect-output",
        payload={"outputs": {"approved": {"resident_id": "resident_123456789abc"}}},
    )
    packets = program_packet_routing.effect_output_packet(event, "approved")
    assert len(packets) == 1
    packet = packets[0].to_dict()
    assert packet["key"] == "approved"
    assert packet["message"]["data"]["value"] == {"resident_id": "resident_123456789abc"}
    assert packet["events"] == [event.to_dict()]
    assert program_packet_routing.effect_output_packet(event, "missing") == []


def test_event_source_named_output_port_is_restricted_to_effect_events():
    target = {"id": "resident_123456789abc"}
    source = {"id": "event_source_fixture", "kind": "event_source",
              "config": {"event_type": "effect.succeeded"}}
    ends = _WireEnds("event_source_fixture", target["id"], None, target, source, None)
    assert _route_ports(ends, "output:approved", "") == ("output:approved", "invoke")
    source["config"]["event_type"] = "manual.triggered"
    try:
        _route_ports(ends, "output:approved", "")
    except ValueError as exc:
        assert "只有 Effect 结果事件" in str(exc)
    else:
        raise AssertionError("ordinary event source accepted a named output port")


def test_resident_named_output_requires_a_valid_structured_packet_selection():
    wires = [{"source_port": "output:approved"}]
    packets, error = program_execution._resident_output_packets(
        "plain text", wires, message_id="message_fixture", trigger_path_id="path_fixture",
    )
    assert packets == []
    assert "<packet>" in error

    packets, error = program_execution._resident_output_packets(
        '<packet>{"key":"approved","message":{"text":"ok"}}</packet>',
        wires, message_id="message_fixture", trigger_path_id="path_fixture",
    )
    assert not error
    assert [packet.key for packet in packets] == ["approved"]

    packets, error = program_execution._resident_output_packets(
        "plain text", [{"source_port": "output"}],
        message_id="message_fixture", trigger_path_id="path_fixture",
    )
    assert not error
    assert [packet.key for packet in packets] == ["default"]


def test_port_barrier_freezes_cross_source_routes_and_completes_once(monkeypatch):
    root = {"payload": {"trigger_path_id": "path_fixture"}}

    class Result:
        rowcount = 1
        def __init__(self, row=None):
            self.row = row
        def fetchone(self):
            return self.row

    class Connection:
        def execute(self, sql, params=()):
            nonlocal root
            if sql.startswith("SELECT input_json"):
                return Result({"input_json": root})
            if sql.startswith("UPDATE trigger_paths"):
                import json
                root = json.loads(params[0])
                return Result()
            raise AssertionError("unexpected Trigger Path SQL")

    class Database:
        from contextlib import contextmanager
        @contextmanager
        def transaction(self):
            yield Connection()

    class Store:
        database = Database()

    monkeypatch.setattr(trigger_paths, "data_store", lambda: Store())
    event = primitives.make_event(
        "manual.triggered", correlation="port-barrier", payload={"trigger_path_id": "path_fixture"},
    )
    packet_a = primitives.make_packet("a", "first").to_dict()
    packet_b = primitives.make_packet("b", "second").to_dict()
    waiting = trigger_paths.record_port_barrier(
        "lineage_fixture", event, group_id="g", target_id="resident_target", target_port="invoke",
        expected_wire_ids=["wire_a", "wire_b"], wire_id="wire_b", packets=[packet_b],
    )
    assert waiting["status"] == "waiting"
    completed = trigger_paths.record_port_barrier(
        "lineage_fixture", event, group_id="g", target_id="resident_target", target_port="invoke",
        expected_wire_ids=["wire_a", "wire_b"], wire_id="wire_a", packets=[packet_a],
    )
    assert completed["status"] == "completed"
    assert [packet["key"] for packet in completed["packets"]] == ["a", "b"]
    assert trigger_paths.record_port_barrier(
        "lineage_fixture", event, group_id="g", target_id="resident_target", target_port="invoke",
        expected_wire_ids=["wire_a", "wire_b"], wire_id="wire_a", packets=[packet_a],
    )["status"] == "already_completed"


def test_port_barrier_is_frozen_on_origin_and_shared_by_descendant_paths(monkeypatch):
    root = {"payload": {"trigger_path_id": "path_origin"}}

    class Result:
        rowcount = 1
        def __init__(self, row=None):
            self.row = row
        def fetchone(self):
            return self.row

    class Connection:
        def execute(self, sql, params=()):
            nonlocal root
            if sql.startswith("SELECT input_json"):
                return Result({"input_json": root})
            if sql.startswith("UPDATE trigger_paths"):
                import json
                root = json.loads(params[0])
                return Result()
            raise AssertionError("unexpected Trigger Path SQL")

    class Database:
        from contextlib import contextmanager
        @contextmanager
        def transaction(self):
            yield Connection()

    class Store:
        database = Database()

    monkeypatch.setattr(trigger_paths, "data_store", lambda: Store())
    expected = ["wire_a", "wire_b"]
    trigger_paths.freeze_port_barriers("lineage_fixture", primitives.make_event(
        "manual.triggered", correlation="origin", payload={
            "trigger_path_id": "path_origin", "trigger_origin_path_id": "path_origin",
        },
    ), [{"group_id": "g", "target_id": "resident_target", "target_port": "invoke",
         "expected_wire_ids": expected}])
    barrier = next(iter(root["_port_runtime"]["barriers"].values()))
    assert barrier["expected_wire_ids"] == expected
    assert barrier["arrivals"] == {}

    packet_a = primitives.make_packet("a", "first").to_dict()
    packet_b = primitives.make_packet("b", "second").to_dict()
    first = primitives.make_event("resident.work_finished", correlation="child-a", payload={
        "trigger_path_id": "path_child_a", "trigger_origin_path_id": "path_origin",
    })
    second = primitives.make_event("resident.work_finished", correlation="child-b", payload={
        "trigger_path_id": "path_child_b", "trigger_origin_path_id": "path_origin",
    })
    waiting = trigger_paths.record_port_barrier(
        "lineage_fixture", first, group_id="g", target_id="resident_target", target_port="invoke",
        expected_wire_ids=expected, wire_id="wire_a", packets=[packet_a],
    )
    completed = trigger_paths.record_port_barrier(
        "lineage_fixture", second, group_id="g", target_id="resident_target", target_port="invoke",
        expected_wire_ids=expected, wire_id="wire_b", packets=[packet_b],
    )
    assert waiting["status"] == "waiting"
    assert completed["status"] == "completed"
    assert [packet["key"] for packet in completed["packets"]] == ["a", "b"]


def test_empty_all_arrived_input_propagates_through_multi_input_resident(monkeypatch):
    event = primitives.make_event(
        "manual.triggered", correlation="empty-join-chain",
        payload={"trigger_path_id": "path_empty_chain"},
    )
    batch = program_packet_routing.PacketWireBatch
    plan = {"wires": [
        {"id": "wire_in_a", "kind": "route", "source": "resident_source_a",
         "target": "resident_mid", "config": {"all_arrived": True, "all_arrived_group": "upstream"}},
        {"id": "wire_in_b", "kind": "route", "source": "resident_source_b",
         "target": "resident_mid", "config": {"all_arrived": True, "all_arrived_group": "upstream"}},
        {"id": "wire_out", "kind": "route", "source": "resident_mid",
         "target": "resident_leaf", "config": {"all_arrived": True, "all_arrived_group": "downstream"}},
    ]}
    recorded = []

    def iter_batches(_lineage, _plan, source, _event, _packets, wires, _by_port):
        for wire in wires:
            if source == "resident_source_a" and wire["id"] == "wire_in_a":
                yield batch("wire_in_a", "resident_mid", "agent", None,
                            wire["config"], [])
            elif source == "resident_mid" and wire["id"] == "wire_out":
                yield batch("wire_out", "resident_leaf", "agent", None,
                            wire["config"], [])

    def record(_lineage, _event, *, group_id, target_id, target_port,
               expected_wire_ids, wire_id, packets):
        recorded.append((group_id, wire_id, list(expected_wire_ids), packets))
        assert target_port == "invoke"
        assert packets == []
        return {"status": "completed", "wire_ids": list(expected_wire_ids),
                "packets": [], "all_empty": True}

    monkeypatch.setattr(program_packet_routing, "iter_packet_batches", iter_batches)
    monkeypatch.setattr(trigger_paths, "record_port_barrier", record)
    monkeypatch.setattr(trigger_paths, "freeze_port_barriers", lambda *_: None)
    invocations = []
    monkeypatch.setattr(program_execution._PacketDispatch, "to_invoke_target_group",
                        lambda *args: invocations.append(args) or {"status": "completed"})

    program_execution.dispatch_program_packets(
        {"lineage_id": "lineage_fixture"}, plan, "resident_source_a", event,
        [], "resident_fixture", packet_wires=[plan["wires"][0]], ports=None,
    )

    assert [(group, wire) for group, wire, _, _ in recorded] == [
        ("upstream", "wire_in_a"), ("downstream", "wire_out"),
    ]
    assert recorded[0][2] == ["wire_in_a", "wire_in_b"]
    assert invocations == []


def test_reset_wire_clears_trigger_origin_traversal_keys(monkeypatch):
    calls = []

    class Result:
        rowcount = 2

    class Connection:
        def execute(self, sql, params):
            calls.append((sql, params))
            return Result()

    class Database:
        from contextlib import contextmanager
        @contextmanager
        def transaction(self):
            yield Connection()

    class Store:
        database = Database()

    monkeypatch.setattr(trigger_paths, "data_store", lambda: Store())
    assert trigger_paths.clear_trigger_traversal("lineage_fixture", "wire_fixture", "loop_fixture") == 2
    assert "trigger_traversals" in calls[0][0]
    assert "FROM trigger_path_work" in calls[0][0]
    keys = ["wire_fixture", "loop_fixture"]
    assert calls[0][1] == ("lineage_fixture", keys, keys)
