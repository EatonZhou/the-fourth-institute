"""Messages and immutable facts share routing, selection and aggregation.

:module: platform.core
"""
import json

import pytest

from management_portal.society_service.lineage import primitives as packets
from management_portal.society_service.lineage import program_arguments as lineage_program_arguments, program_compilation as lineage_program_compilation, program_packet_routing
from management_portal.society_service.lineage.program_packet_routing import packet_envelopes
from tests.support.lineage_primitives_test_support import primitive_store  # noqa: F401
from tests.support import society_service_test_support as support
from management_portal.society_service.lineage import domain as lineage_domain, lifecycle as lineage_lifecycle

RESIDENT = "resident_111111111111"


@pytest.mark.parametrize("closing_tag", ["</packet>", "", "   \n"])
def test_reply_packet_decodes_complete_json_even_without_final_closing_tag(closing_tag):
    """回复末尾的 packet 只要 JSON 完整，缺少结束标签也能解析"""
    # A complete final JSON object is sufficient; the closing tag is optional at EOF.
    value = {"key": "route", "schema": "tfi.hatg-packet.v1",
             "message": {"text": "负责 Router", "data": {"target": RESIDENT, "confidence": 99, "scope": "in"}},
             "events": [], "parent_packet_ids": []}
    result = packets.parse_reply_packets("<packet>" + json.dumps(value) + closing_tag)
    assert result is not None and len(result) == 1
    assert result[0].key == "route"
    assert result[0].message == value["message"]


def test_reply_packet_json_strings_can_contain_packet_tags():
    """packet JSON 字符串中出现的 packet 标签不影响解析"""
    text = 'nested {"text":"literal </packet> and <packet>"}'
    reply = '<PACKET> ' + json.dumps({"key": "route", "message": {"text": text}}) + '</PACKET>'
    result = packets.parse_reply_packets(reply)
    assert result is not None and result[0].message["text"] == text


@pytest.mark.parametrize("reply", [
    "ordinary reply", '{"key":"route","message":{"text":"no opening tag"}}',
    '<packet>{"key":"route","message":{"data":{"target":"resident_111111111111"}',
    '<packet>{"key":"route","message":{"text":"ok"}} trailing text',
    '<packet>{"key":"route","message":{"text":"ok"}}</pack',
    '<packet>[]</packet>', '<packet>{}</packet>',
    '<packet>{"key":"a","message":{"text":"ok"}}</packet><packet>{"key":',
    '<packet>{"key":"a","message":{"text":"ok"}}<packet>{"key":"b","message":{"text":"other"}}</packet>',
    '<packet>{"key":"a","message":{"text":"ok"}}</packet><packet>{"key":"a","message":{"text":"duplicate"}}',
])
def test_reply_packet_does_not_guess_incomplete_or_ambiguous_content(reply):
    """不完整、有多余内容或键重复的回复 packet 一律不解析"""
    assert packets.parse_reply_packets(reply) is None


def test_reply_packet_limits_and_event_provenance_still_apply():
    """回复 packet 数量超过上限或自带事件时不被接受"""
    def block(index):
        return '<packet>' + json.dumps({"key": f"part{index}", "message": {"text": "ok"}})

    reply = ''.join(block(i) + '</packet>' for i in range(packets.MAX_PACKETS - 1)) + block(packets.MAX_PACKETS - 1)
    assert len(packets.parse_reply_packets(reply)) == packets.MAX_PACKETS
    assert packets.parse_reply_packets(reply + '</packet>' + block(packets.MAX_PACKETS)) is None
    forged = {"key": "route", "events": [packets.make_event("manual.triggered").to_dict()]}
    assert packets.parse_reply_packets('<packet>' + json.dumps(forged)) is None


@pytest.mark.parametrize("text,with_event", [("hello", False), (None, True), ("hello", True)])
def test_packet_content_survives_serialization_filter_and_branch(text, with_event):
    """packet 的消息和事件在序列化、过滤条件和连线转发后保持不变"""
    event = packets.make_event("manual.triggered", correlation="test-packet")
    packet = packets.make_packet("sample", text, events=[event.to_dict()] if with_event else [])
    value = packets.packet_envelope(packet, event_id=event.id, from_node_id=RESIDENT, source_wire_id="wire_source")
    condition = {"conditions": [{"from": "packet.events.0.type", "operator": "equals", "value": "manual.triggered"}]}
    assert packets.select_packets([value], condition) == ([value] if with_event else [])
    forwarded = packet_envelopes({"id": "wire_forward"}, event, "filter_test", [value])
    assert forwarded == [value]
    assert forwarded[0]["message"] == ({"text": text} if text else None)


def test_packet_output_port_selects_named_packets_without_reducer_runtime():
    """Named output ports select only matching packet keys; route owns fanout."""
    values = [packets.make_packet("approve", "yes").to_dict(),
              packets.make_packet("reject", "no").to_dict()]
    assert [item["key"] for item in program_packet_routing.packets_for_output_port(values, "output:approve")] == ["approve"]
    assert [item["key"] for item in program_packet_routing.packets_for_output_port(values, "output")] == ["approve", "reject"]


def test_packets_reject_empty_content_and_conflicting_facts():
    """packet 没有任何内容或同一事件带不同内容时被拒绝"""
    with pytest.raises(ValueError, match="至少包含"):
        packets.normalize_packet({})
    event = packets.make_event("manual.triggered", correlation="conflict").to_dict()
    with pytest.raises(ValueError, match="不同事实"):
        packets.make_packet("facts", events=[event, {**event, "payload": {"data": {"other": True}}}])


def test_route_compiles_the_same_output_port_for_resident_and_event_source():
    """Resident and Event Source routes share output ports and invoke only valid targets."""
    effect = "effect_222222222222"
    source = "event_source_111111111111"
    program = {"components": [{"id": source, "kind": "event_source", "config": {"event_type": "manual.triggered"}},
                              {"id": effect, "kind": "effect", "config": {}}],
               "wires": [{"id": "wire_111111111111", "kind": "route", "source": source, "target": effect},
                         {"id": "wire_222222222222", "kind": "route", "source": RESIDENT, "target": effect}]}
    plan = lineage_program_compilation.compile_program(program, [{"id": RESIDENT}])
    assert {wire["source_port"] for wire in plan["wires"]} == {"output"}
    assert set(plan["invoke_routes"]) == {"wire_111111111111", "wire_222222222222"}
    event = packets.make_event("manual.triggered")
    value = packets.event_packet(event).to_dict()
    assert lineage_program_arguments.resolve_invocation_argument_mapping(
        {"kind": {"from": "packet.events.0.type"}}, event, packet=value,
    ) == {"kind": "manual.triggered"}


def test_named_packet_route_diagnostics_distinguish_direct_and_observed_outputs():
    """普通 Resident 的包键在运行时产生，Effect 结果事件仍校验已声明的字段。"""
    from management_portal.society_service.lineage.program_diagnostics import program_diagnostics

    effect = "effect_222222222222"
    observer = "event_source_111111111111"
    nodes = [{"id": RESIDENT}]
    program = {
        "components": [
            {"id": effect, "kind": "effect", "config": {"script": "output declared=true"}},
            {"id": observer, "kind": "event_source", "config": {"event_type": "effect.succeeded"}},
        ],
        "wires": [
            {"id": "wire_111111111111", "kind": "route", "source": RESIDENT,
             "target": effect, "source_port": "output:approved"},
            {"id": "wire_222222222222", "kind": "watch", "source": observer, "target": effect},
            {"id": "wire_333333333333", "kind": "route", "source": observer,
             "target": RESIDENT, "source_port": "output:undeclared"},
        ],
    }
    invalid = [row["item_id"] for row in program_diagnostics(program, nodes)
               if row["code"] == "wire.invalid_output_port"]
    assert invalid == ["wire_333333333333"]


@pytest.mark.parametrize("drop_all", [False, True])
def test_event_route_fanout_preserves_order_and_applies_route_valves(drop_all):
    """Ordinary Route wires fan out independently; a route valve can drop each packet."""
    from management_portal.society_service.lineage.program_packet_routing import iter_packet_batches
    event = packets.make_event("manual.triggered", correlation="route-fanout")
    packet = packets.event_packet(event).to_dict()
    wires = [
        {"id": "wire_111111111111", "kind": "route", "source": "event_source_111111111111",
         "target": "resident_111111111111", "config": {"valve": {"mode": "all", "conditions": [
             {"from": "packet.events.0.type", "operator": "equals", "value": "never" if drop_all else "manual.triggered"}]}}},
        {"id": "wire_222222222222", "kind": "route", "source": "event_source_111111111111",
         "target": "resident_222222222222", "config": {"valve": {"mode": "all", "conditions": [
             {"from": "packet.events.0.type", "operator": "equals", "value": "never" if drop_all else "manual.triggered"}]}}},
    ]
    batches = list(iter_packet_batches({"nodes": [{"id": "resident_111111111111"}, {"id": "resident_222222222222"}]},
        {"program": {"components": []}}, "event_source_111111111111", event, [packet], wires, None))
    assert [item.target_id for item in batches] == ["resident_111111111111", "resident_222222222222"]
    if drop_all:
        assert [item.packets for item in batches] == [[], []]
    else:
        assert [[packet["key"] for packet in item.packets] for item in batches] == [["event"], ["event"]]
        assert [item.packets[0]["source_wire_id"] for item in batches] == ["wire_111111111111", "wire_222222222222"]


def test_queued_mixed_packet_preserves_large_message_and_fact():
    """排队中的大消息 packet 保留完整提示词和事件"""
    from management_portal.society_service.lineage.program_runtime import _normalize_pending_delivery
    text = "long input " * 10000
    event = packets.make_event("manual.triggered", payload={"prompt": text})
    value = packets.packet_envelope(packets.event_packet(event), event_id=event.id,
                                    from_node_id="event_source_test", source_wire_id="wire_test")
    result = _normalize_pending_delivery({"prompt": text, "packet": value})
    assert result["packet"] == value
    assert result["prompt"] == text.strip()
