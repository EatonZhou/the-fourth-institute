"""Route packet fanout while preserving producer identity and delivery order."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Iterator

from . import primitives as lineage_primitives, program_arguments as lineage_program_arguments, program_vocabulary as lineage_program_vocabulary
from .values import _clone_json, _text


def input_prompt(packet: dict[str, Any], arguments: dict[str, Any], mapping: dict[str, Any], *, overridden: bool = False) -> str:
    """Compose a route's fixed task and message once, respecting explicit mapping."""
    def references_message(value):
        if isinstance(value, dict):
            return value.get("from") in {"packet.message.text", "event.payload.prompt"} or any(references_message(item) for item in value.values())
        return isinstance(value, list) and any(references_message(item) for item in value)

    authored = lineage_primitives.normalize_invocation_prompt(arguments.get("prompt"))
    if overridden or references_message(mapping.get("prompt")):
        return authored
    message = packet.get("message") or {}
    emitted = lineage_primitives.normalize_invocation_prompt(message.get("text"))
    return lineage_primitives.normalize_invocation_prompt("\n\n".join(part for part in (authored, emitted) if part))


@dataclass(frozen=True)
class PacketWireBatch:
    wire_id: str
    target_id: str
    target_kind: str
    target_node: dict[str, Any] | None
    config: dict[str, Any]
    packets: list[dict[str, Any]]
    target_port: str = "invoke"


def compiled_invocation(plan: dict[str, Any], wire_id: object) -> dict[str, Any]:
    route = (
        (plan.get("invoke_routes") or {}).get(str(wire_id or ""))
        if isinstance(plan.get("invoke_routes"), dict)
        else None
    )
    invocation = (
        route.get("invocation")
        if isinstance(route, dict) and isinstance(route.get("invocation"), dict)
        else {}
    )
    return {
        "profile_key": _text(invocation.get("profile_key"), 96),
        "arguments": _clone_json(
            invocation.get("arguments")
            if isinstance(invocation.get("arguments"), dict)
            else {}
        ),
    }


def resolved_invoke_arguments(
    plan: dict[str, Any],
    wire_id: object,
    event: lineage_primitives.LineageEvent,
    *,
    packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return lineage_program_arguments.resolve_invocation_argument_mapping(
        compiled_invocation(plan, wire_id)["arguments"], event, packet=packet
    )


def packet_invoke_prompt(
    event: lineage_primitives.LineageEvent,
    *,
    source_node_id: str,
    source_resident_id: str,
    routed_by_node_id: str,
    prompt: str,
    include_envelope: bool,
    packet_id: str = "",
    packet_key: str = "",
    packet: dict[str, Any] | None = None,
) -> str:
    import json
    prompt = prompt or "请继续推进当前职责，并给出可复核结果。"
    if not include_envelope:
        return prompt
    source_label = "来源 Resident" if source_resident_id else "来源组件"
    source_identity = source_resident_id or source_node_id
    provenance_lines = [f"{source_label}：{source_identity}"]
    if routed_by_node_id and routed_by_node_id != source_node_id:
        provenance_lines.append(f"经由组件：{routed_by_node_id}")
    return lineage_primitives.normalize_invocation_prompt("\n\n".join(
        [
            "[HATG Packet]",
            (
                "\n".join(provenance_lines)
                + "\n"
                f"触发 Event：{event.type} ({event.id})\n"
                f"Packet：{packet_key or 'default'}"
                + (f" ({packet_id})" if packet_id else "")
            ),
            prompt,
            json.dumps({key: value for key, value in {
                "events": (packet or {}).get("events"),
                "data": ((packet or {}).get("message") or {}).get("data"),
            }.items() if value}, ensure_ascii=False) if packet and (packet.get("events") or (packet.get("message") or {}).get("data")) else "",
        ]
    ))


def packet_envelopes(
    wire: dict[str, Any],
    event: lineage_primitives.LineageEvent,
    source_node_id: str,
    packets: list[lineage_primitives.Packet | dict[str, Any]],
) -> list[dict[str, Any]]:
    """Preserve producer identity when a Filter or Selector forwards a Packet."""
    wire_id = str(wire.get("id") or "")
    envelopes: list[dict[str, Any]] = []
    for index, packet in enumerate(packets):
        if (
            isinstance(packet, dict)
            and str(packet.get("id") or "")
            and str(packet.get("event_id") or "") == event.id
            and str(packet.get("from_node_id") or "")
            and str(packet.get("source_wire_id") or "")
        ):
            lineage_primitives.normalize_packet(
                {
                    key: packet[key]
                    for key in ("schema", "key", "message", "events", "priority", "parent_packet_ids")
                    if key in packet
                }
            )
            envelopes.append(dict(packet))
            continue
        envelopes.append(
            lineage_primitives.packet_envelope(
                packet,
                event_id=event.id,
                from_node_id=source_node_id,
                source_wire_id=wire_id,
                index=index,
            )
        )
    return envelopes


def packets_through_valve(
    packets: list[dict[str, Any]], valve: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Apply the bounded all/any condition set authored on a Route."""
    if not isinstance(valve, dict):
        return packets
    return lineage_primitives.select_packets(packets, valve)


def packets_for_output_port(packets, source_port: object):
    """Resolve output:<Packet key> using the key selected by its producer."""
    port = _text(source_port, 160)
    if not port.startswith("output:"):
        return list(packets)
    key = port[len("output:"):]
    return [
        packet for packet in packets
        if isinstance(packet, (dict, lineage_primitives.Packet))
        and str((packet.to_dict() if isinstance(packet, lineage_primitives.Packet) else packet).get("key") or "") == key
    ]


def apply_packet_group_settings(packets: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any]:
    """Apply an input port's selected Packet grouping/output settings."""
    if not packets:
        raise ValueError("packet_group 至少需要一个 Packet")
    strategy = _text(settings.get("strategy"), 40).lower() or "join"
    if strategy == "highest_priority":
        selected = [max(packets, key=lambda packet: int(packet.get("priority") or 0))]
    elif strategy == "first":
        selected = packets[:1]
    elif strategy == "join":
        selected = packets
    else:
        raise ValueError("packet_group.strategy 无效")
    messages = [packet["message"] for packet in selected if packet.get("message")]
    text = str(settings.get("separator") or "\n\n").join(
        str(message.get("text") or "") for message in messages if message.get("text")
    )
    data = [message["data"] for message in messages if message.get("data")]
    content_parts = [part for message in messages for part in message.get("content_parts") or []]
    events = [event for packet in selected for event in packet.get("events") or []]
    return lineage_primitives.make_packet(
        _text(settings.get("output_key"), 64) or "reduced", text,
        data={"items": data} if data else None,
        content_parts=content_parts or None,
        events=events,
        priority=max(int(packet.get("priority") or 0) for packet in selected),
        parent_packet_ids=[str(packet["id"]) for packet in packets if packet.get("id")],
    ).to_dict()


def effect_output_packet(event: lineage_primitives.LineageEvent, output_key: str):
    """Expose one declared Effect output as a named Packet port."""
    if event.type == lineage_program_vocabulary.EFFECT_OUTCOME_EVENT_TYPE:
        outputs = event.payload.get("outputs")
        value = outputs.get(output_key) if isinstance(outputs, dict) else None
        found = isinstance(outputs, dict) and output_key in outputs
    elif event.type == lineage_program_vocabulary.EFFECT_FAILURE_EVENT_TYPE:
        found = output_key in event.payload
        value = event.payload.get(output_key)
    else:
        return []
    if not found:
        return []
    return [lineage_primitives.make_packet(
        output_key, data={"value": value}, events=[event.to_dict()],
    )]


def advance_trigger_traversal(event, wire_id: str, maximum: int | None, *, traversal_group: str = ""):
    """Carry route counts with the triggering Event; return None at the cap."""
    if maximum is None:
        return event
    payload = dict(event.payload)
    counts = dict(payload.get("trigger_traversals") or {})
    key = str(traversal_group or wire_id)
    used = max(0, int(counts.get(key) or 0))
    if used >= maximum:
        return None
    counts[key] = used + 1
    payload["trigger_traversals"] = counts
    payload.setdefault("trigger_origin_id", str(payload.get("trigger_origin_id") or event.id))
    return lineage_primitives.normalize_event({**event.to_dict(), "payload": payload})


def iter_packet_batches(
    lineage: dict[str, Any],
    plan: dict[str, Any],
    source_node_id: str,
    event: lineage_primitives.LineageEvent,
    packets: list[lineage_primitives.Packet | dict[str, Any]],
    packet_wires: Iterable[dict[str, Any]],
    packets_by_source_port: dict[
        str, list[lineage_primitives.Packet | dict[str, Any]]
    ] | None,
) -> Iterator[PacketWireBatch]:
    """Yield one batch just before its side effects, never validate future wires early."""
    wires = [
        wire
        for wire in packet_wires
        if (
            isinstance(wire, dict)
            and str(wire.get("kind") or "") == "route"
            and str(wire.get("source") or "") == source_node_id
        )
    ]
    nodes = {
        str(node.get("id") or ""): node
        for node in lineage.get("nodes") or []
        if isinstance(node, dict)
    }
    components = {
        str(component.get("id") or ""): component
        for component in (plan.get("program") or {}).get("components") or []
        if isinstance(component, dict)
    }
    for wire in wires:
        wire_id = str(wire.get("id") or "")
        target_id = str(wire.get("target") or "")
        config = wire.get("config") if isinstance(wire.get("config"), dict) else {}
        wire_packets = (
            packets_by_source_port.get(str(wire.get("source_port") or ""), [])
            if packets_by_source_port is not None
            else packets
        )
        wire_packets = packets_for_output_port(wire_packets, wire.get("source_port"))
        selected = packet_envelopes(wire, event, source_node_id, wire_packets)
        selected = packets_through_valve(selected, config.get("valve"))
        component = components.get(target_id)
        component_kind = str((component or {}).get("kind") or "")
        target_kind = "effect" if component_kind == "effect" else "agent"
        yield PacketWireBatch(
            wire_id, target_id, target_kind, nodes.get(target_id), config, selected,
            str(wire.get("target_port") or "invoke"),
        )
