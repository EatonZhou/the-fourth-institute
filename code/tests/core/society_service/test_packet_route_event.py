from management_portal.society_service.lineage import primitives, program_execution, program_packet_routing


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
