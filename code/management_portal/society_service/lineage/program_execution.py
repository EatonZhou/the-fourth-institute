"""Program and Resident execution policy. Aggregate writes remain in the supplied authority ports."""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from .program_effect_execution import ProgramEffectAuthority
    from .program_event_dispatch import ProgramEventAuthority

from management_common.terminal_status import TERMINAL_STATUSES
from . import event_delivery as lineage_event_delivery, instruction_context as lineage_instruction_context, primitives as lineage_primitives, program_arguments as lineage_program_arguments, program_identity as lineage_program_identity, program_packet_routing as lineage_program_packet_routing, program_resident_inputs as lineage_program_resident_inputs, program_vocabulary as lineage_program_vocabulary, program_wire_queue as lineage_program_wire_queue; from ..resident import message_contract as resident_message_contract; from ..graph import paths as trigger_paths, delivery_budget as wire_delivery_budget
from management_common.limit_contract import normalize_optional_limit
from .event_claims import defer_program_event_route as _defer_program_event_route
from .program_contracts import _program_event_source_contract_fingerprint
from .program_packet_routing import compiled_invocation as _program_compiled_invocation
from .program_packet_routing import resolved_invoke_arguments as _program_resolved_invoke_arguments
from .program_queries import _compiled_program, _program_packet_wires
from .values import _bool, _clone_json


LOGGER = logging.getLogger(__name__)


class ProgramExecutionState(Protocol):
    def lineage_execution_authority(self, lineage_id: str) -> AbstractContextManager[None]: ...
    def lineage_scope(self, lineage_id: str, *, operation: str = "") -> AbstractContextManager[None]: ...
    def read_lineage(self, lineage_id: str, *, actor: str) -> dict[str, Any]: ...
    def ensure_manager(self, lineage: dict[str, Any], actor: str) -> None: ...
    def now_iso(self) -> str: ...
    def resume_program_execution_principal(self, lineage_id: str, event: lineage_primitives.LineageEvent, resident_id: str) -> str: ...


class ProgramResidentDelivery(Protocol):
    def send_node_message(self, node: dict[str, Any], prompt: str, actor: str, **options: Any) -> object: ...
    def register_program_agent_invocation(self, lineage_id: str, target_id: str, message_id: str, event: lineage_primitives.LineageEvent, source_wire_id: str, actor: str) -> dict[str, Any]: ...
    def completed_message_evidence(self, node: dict[str, Any], message_id: str, actor: str) -> dict[str, Any]: ...


class ProgramExecutionFlow(Protocol):
    def dispatch_lineage_program_event(self, lineage_id: str, event_source_id: str, event: lineage_primitives.LineageEvent | dict[str, Any], actor: str, **options: Any) -> dict[str, Any]: ...
    def event_authority(self) -> ProgramEventAuthority: ...
    def effect_authority(self) -> ProgramEffectAuthority: ...


@dataclass(frozen=True)
class ProgramExecutionPorts:
    state: ProgramExecutionState
    resident: ProgramResidentDelivery
    flow: ProgramExecutionFlow


def _make_program_effect_invocation(
    event: lineage_primitives.LineageEvent,
    *,
    source_kind: str,
    source_id: str = "",
    source_wire_id: str = "",
    arguments: dict[str, Any] | None = None,
    argument_mapping: dict[str, Any] | None = None,
    argument_overrides: dict[str, Any] | None = None,
    prompt: object = "",
    from_resident_id: str = "",
    packet: dict[str, Any] | None = None,
    packets: list[dict[str, Any]] | None = None,
    include_envelope: bool = True,
) -> lineage_primitives.EffectInvocation:
    """Adapt one Route packet to the Effect runtime input."""

    dynamic_arguments = dict(
        event.payload.get("arguments")
        if isinstance(event.payload.get("arguments"), dict)
        else {}
    )
    if isinstance(arguments, dict):
        dynamic_arguments.update(arguments)
    input_prompt = (
        lineage_primitives.normalize_invocation_prompt(prompt)
        or lineage_primitives.normalize_invocation_prompt(dynamic_arguments.get("prompt"))
        or lineage_primitives.normalize_invocation_prompt(event.payload.get("prompt"))
    )
    if input_prompt:
        dynamic_arguments["prompt"] = input_prompt
    if "content_parts" in event.payload:
        dynamic_arguments["content_parts"] = event.payload["content_parts"]
    if 'message_metadata' in (event.payload.get('data') or {}):
        dynamic_arguments['message_metadata'] = event.payload['data']['message_metadata']
    if isinstance(packet, dict) and (packet.get("message") or {}).get("content_parts"):
        dynamic_arguments["content_parts"] = packet["message"]["content_parts"]
    if packets is not None:
        dynamic_arguments["packets"] = packets
    envelope = (
        packet
        if isinstance(packet, dict)
        else lineage_primitives.event_packet(event).to_dict()
    )
    if isinstance(argument_mapping, dict):
        dynamic_arguments.update(
            lineage_program_arguments.resolve_invocation_argument_mapping(argument_mapping, event, packet=envelope)
        )
    if argument_overrides:
        dynamic_arguments.update(lineage_primitives.normalize_invocation_arguments(argument_overrides))
    return lineage_primitives.make_effect_invocation(
        event,
        arguments=dynamic_arguments,
        source_kind=source_kind,
        source_id=source_id,
        source_wire_id=source_wire_id,
        from_resident_id=from_resident_id,
        include_envelope=include_envelope,
        packet=envelope,
    )


def program_event_route_can_consume(
    lineage_id: str,
    lineage: dict[str, Any],
    route: dict[str, Any],
    actor: str,
    *, authority: ProgramEventAuthority,
) -> tuple[bool, str]:
    """Return whether the wire target can accept a new Event right now."""

    target_kind = str(route.get("target_kind") or "")
    if target_kind == "effect":
        return True, ""
    target_id = str(route.get("target_id") or "")
    target = next(
        (
            node
            for node in lineage.get("nodes") or []
            if (
                isinstance(node, dict)
                and str(node.get("id") or "") == target_id
            )
        ),
        None,
    )
    if not target:
        return False, "target_missing"
    if authority.node_has_active_execution(target, actor):
        return False, "resident_running"
    return True, ""


































def _resident_output_packets(reply, packet_wires, *, message_id, trigger_path_id):
    """Resolve the declared output selection contract before opening routes."""
    structured = lineage_primitives.parse_reply_packets(reply)
    requires_named_outputs = any(
        str(wire.get("source_port") or "").startswith("output:")
        for wire in packet_wires
    )
    if requires_named_outputs and structured is None:
        return [], "此 Resident 的路由选择了命名输出端口；回复必须包含有效的 <packet>{...}</packet> Packet。"
    if structured:
        return list(structured), ""
    return [lineage_primitives.make_packet(
        "default", reply,
        data={"message_id": message_id, "trigger_path_id": trigger_path_id},
    )], ""


def complete_agent_invocations(
    lineage_id: str,
    source_node_id: str,
    source_node: dict[str, Any],
    message_id: str,
    actor: str,
    completed_at: str,
    *,
    ports: ProgramExecutionPorts,
) -> dict[str, Any]:
    """Settle an ordinary Resident input, then finish its output outside authority."""
    invocations = lineage_program_resident_inputs.settle_resident_handoffs(
        lineage_id, message_id=message_id, resident_id=source_node_id,
        status="completed", completed_at=completed_at,
    )
    return finish_agent_completion(
        lineage_id, source_node_id, source_node, message_id, actor, completed_at, invocations, ports=ports,
    )


def finish_agent_completion(
    lineage_id: str,
    source_node_id: str,
    source_node: dict[str, Any],
    message_id: str,
    actor: str,
    completed_at: str,
    invocations: list[dict[str, Any]],
    *,
    ports: ProgramExecutionPorts,
) -> dict[str, Any]:
    """Read evidence and route already settled handoffs; never settle again."""
    _lineage_scope = ports.state.lineage_scope
    _read_lineage = ports.state.read_lineage
    _completed_message_evidence = ports.resident.completed_message_evidence
    dispatch_lineage_program_event = ports.flow.dispatch_lineage_program_event

    try:
        evidence = _completed_message_evidence(source_node, message_id, actor)
    except (KeyError, PermissionError, ValueError):
        evidence = {}
    # Chat-initiated turns have no incoming HATG invocation; their Output
    # still starts a fresh Packet path after the Resident completes.
    with _lineage_scope(lineage_id):
        lineage = _read_lineage(lineage_id, actor=actor)
        plan = _compiled_program(lineage)
        packet_wires = [
            wire
            for wire in plan.get("wires") or []
            if isinstance(wire, dict)
            and str(wire.get("kind") or "") == "route"
            and str(wire.get("source") or "") == source_node_id
        ]
        all_finished_sources = [
            (str(source_id), dict(source))
            for source_id, source in (plan.get("event_sources") or {}).items()
            if isinstance(source, dict)
            and str(source.get("event_type") or "")
            == "residents.all_finished"
        ]
        lineage_snapshot = _clone_json(lineage)

    packet_results: list[dict[str, Any]] = []
    finished_results: list[dict[str, Any]] = []
    reply = str(evidence.get("reply") or "").strip()
    if reply and packet_wires:
        event = trigger_paths.begin_resident_output(lineage_id, source_node_id, message_id, at=completed_at, actor=actor)
        output_path_id = event.payload["trigger_path_id"]
        output_packets, output_error = _resident_output_packets(
            reply, packet_wires, message_id=message_id, trigger_path_id=output_path_id,
        )
        if output_error:
            trigger_paths.event_settled(
                output_path_id, source_node_id, event.id, error=output_error,
            )
            packet_results.append({
                "status": "failed", "error": output_error,
                "trigger_path_id": output_path_id, "event_id": event.id,
            })
        else:
            packet_results.append(
                dispatch_program_packets(
                    lineage_snapshot,
                    plan,
                    source_node_id,
                    event,
                    output_packets,
                    actor,
                    packet_wires=packet_wires,
                    ports=ports,
                )
            )
            trigger_paths.event_settled(output_path_id, source_node_id, event.id)
    for invocation in invocations:
        trigger_path_id = str(invocation.get("trigger_path_id") or "")
        run_invocations = lineage_program_resident_inputs.path_resident_inputs(
            lineage_id, trigger_path_id
        )
        for event_source_id, source in all_finished_sources:
            configured_path_id = str(source.get("trigger_path_id") or "$trigger_path.id")
            if configured_path_id not in {"$trigger_path.id", trigger_path_id}:
                continue
            expected = set(source.get("resident_ids") or [])
            statuses = {
                resident_id: [
                    str(item.get("status") or "")
                    for item in run_invocations
                    if str(item.get("resident_id") or "") == resident_id
                ]
                for resident_id in expected
            }
            if not expected or any(
                not values or any(value != "completed" for value in values)
                for values in statuses.values()
            ):
                continue
            finished_event = lineage_primitives.make_event(
                "residents.all_finished",
                payload={
                    "cause": trigger_paths.execution_cause(source_node_id, message_id),
                    "resident_ids": sorted(expected),
                    "resident_count": len(expected),
                },
                correlation=f"{event_source_id}:{trigger_path_id}",
            )
            result = dispatch_lineage_program_event(
                lineage_id,
                event_source_id,
                finished_event,
                actor,
                cursor=f"resident-path-finished:{trigger_path_id}",
                expected_event_source_contract=(
                    _program_event_source_contract_fingerprint(source)
                ),
            )
            finished_results.append(result)
    return {
        "lineage_id": lineage_id,
        "invocations": invocations,
        "packet_results": packet_results,
        "all_finished_results": finished_results,
    }


@dataclass(frozen=True)
class _PacketDispatch:
    """The compiled scope one Packet collection is routed in, and the steps per target kind."""

    lineage: dict[str, Any]
    plan: dict[str, Any]
    source_node_id: str
    event: lineage_primitives.LineageEvent
    actor: str
    state: str
    invocation_arguments: dict[str, Any] | None
    ports: ProgramExecutionPorts

    @property
    def lineage_id(self) -> str:
        return str(self.lineage.get("lineage_id") or "")




    def invocation_input(self, wire_id: str, packet: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """The arguments and prompt one Packet invokes its target with."""

        arguments = _program_resolved_invoke_arguments(self.plan, wire_id, self.event, packet=packet)
        if self.invocation_arguments:
            arguments.update(lineage_primitives.normalize_invocation_arguments(self.invocation_arguments))
        prompt = lineage_program_packet_routing.input_prompt(
            packet, arguments, _program_compiled_invocation(self.plan, wire_id)["arguments"],
            overridden="prompt" in (self.invocation_arguments or {}),
        )
        return arguments, prompt

    def to_effect(
        self, batch: lineage_program_packet_routing.PacketWireBatch, packet: dict[str, Any],
        arguments: dict[str, Any], prompt: str, *, packets: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        from . import program_effect_execution as lineage_program_effect_execution

        event = self.event
        if batch.config.get("max_traversals") and event.payload.get("route_path"):
            event = replace(event, payload={**event.payload, "route_path": ""})
        invocation = _make_program_effect_invocation(
            event,
            source_kind="packet",
            source_id=self.source_node_id,
            source_wire_id=batch.wire_id,
            prompt=prompt,
            argument_overrides=arguments,
            packet=packet,
            packets=packets,
            from_resident_id=self.source_node_id if self.source_node_id.startswith("resident_") else "",
            include_envelope=_bool(batch.config.get("include_envelope"), True),
            argument_mapping=_program_compiled_invocation(self.plan, batch.wire_id)["arguments"],
        )
        return lineage_program_effect_execution._execute_program_effect_component(
            self.lineage, self.plan, batch.target_id, invocation, self.actor,
            host=self.ports.flow.effect_authority(),
        )

    def to_resident(
        self, batch: lineage_program_packet_routing.PacketWireBatch, packet: dict[str, Any], prompt: str,
        *, packets: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Deliver now when the Resident can take it; otherwise drop at the message limit or defer."""

        if not batch.target_node:
            raise ValueError("Packet Invoke 的下游已不存在")
        if packets is not None and not batch.config.get("packet_group"):
            packet = lineage_primitives.normalize_packet({
                "key": "merged",
                "message": {
                    "text": "\n\n".join(
                        lineage_primitives.packet_prompt(item) for item in packets
                    ),
                    "data": {"packets": packets},
                },
                "events": list(dict.fromkeys(
                    event for item in packets for event in item.get("events") or []
                )),
                "priority": max((int(item.get("priority") or 0) for item in packets), default=0),
                "parent_packet_ids": [str(item.get("id") or "") for item in packets if item.get("id")],
            }).to_dict()
        packet_invocation = {
            "source_kind": "packet",
            "source_id": self.source_node_id,
            "source_wire_id": batch.wire_id,
            "prompt": prompt,
            "packet": packet,
            "include_envelope": _bool(batch.config.get("include_envelope"), False),
        }
        packet_route = {
            "wire_id": batch.wire_id,
            "target_id": batch.target_id,
            "target_kind": "agent",
            "config": batch.config,
        }
        can_consume, reason = program_event_route_can_consume(
            self.lineage_id, self.lineage, packet_route, self.actor,
            authority=self.ports.flow.event_authority(),
        )
        policy = batch.config.get("unavailable_policy") or lineage_program_vocabulary.DEFAULT_EVENT_UNAVAILABLE_POLICY
        # Loop output and ordinary Resident replies open independent Packet
        # paths. Event Sources have already claimed their own wire, and
        # Port barriers settle output through their enclosing activation.
        fifo = (
            self.source_node_id.startswith(("loop_", "resident_"))
            and policy == "queue"
            and not _bool(batch.config.get("parallel"), False)
        )
        budget = wire_delivery_budget.views(str(self.lineage["lineage_id"]), {batch.wire_id: batch.config})[batch.wire_id]
        if can_consume and not fifo:
            return _dispatch_program_packet_to_agent(
                self.lineage, batch.target_id, self.event, packet_invocation, self.actor, ports=self.ports,
            )
        if budget["message_limit_reached"]:
            return {"status": "dropped", "reason": "message_limit_reached", "target_id": batch.target_id}
        cursor = f"packet:{self.event.id}:{self.source_node_id}:{batch.wire_id}:{packet.get('id')}"
        queued = _defer_program_event_route(
            self.lineage_id,
            self.source_node_id,
            packet_route,
            self.event,
            cursor,
            reason=reason or "wire_backlog",
            invocation=packet_invocation,
        )
        if not can_consume or queued["status"] != "queued":
            return queued
        # Admission and replay claim the same durable FIFO. Only send live
        # if this Packet is still the head and nobody else claimed it.
        pending = lineage_program_wire_queue.claim_pending_event(
            self.lineage_id, batch.wire_id, cursor=cursor, require_head=True,
            event_source_id=self.source_node_id, target_id=batch.target_id,
        )
        if not pending or not pending.get("dispatch_token"):
            return queued
        return lineage_event_delivery.deliver_and_settle(
            self.lineage_id, batch.wire_id, batch.target_id, pending["dispatch_token"],
            lambda: {
                "wire_id": batch.wire_id,
                **_dispatch_program_packet_to_agent(
                    self.lineage, batch.target_id, self.event, packet_invocation, self.actor, ports=self.ports,
                ),
            },
        ).result

    def to_invoke_target(self, batch: lineage_program_packet_routing.PacketWireBatch, packet: dict[str, Any]) -> dict[str, Any]:
        arguments, prompt = self.invocation_input(batch.wire_id, packet)
        if batch.target_kind == "effect":
            return self.to_effect(batch, packet, arguments, prompt)
        return self.to_resident(batch, packet, prompt)

    def to_invoke_target_group(self, batch: lineage_program_packet_routing.PacketWireBatch, packets: list[dict[str, Any]]) -> dict[str, Any]:
        """Deliver one frozen all-arrived Packet group to its target."""
        if not packets:
            return {"status": "completed", "reason": "empty_packet_group", "wire_id": batch.wire_id}
        packet = (
            lineage_program_packet_routing.apply_packet_group_settings(packets, batch.config["packet_group"])
            if isinstance(batch.config.get("packet_group"), dict)
            else packets[0]
        )
        arguments, prompt = self.invocation_input(batch.wire_id, packet)
        arguments["packets"] = packets
        if batch.target_kind == "effect":
            return self.to_effect(batch, packet, arguments, prompt, packets=packets)
        return self.to_resident(batch, packet, prompt, packets=packets)


def dispatch_program_packets(
    lineage: dict[str, Any],
    plan: dict[str, Any],
    source_node_id: str,
    event: lineage_primitives.LineageEvent,
    packets: list[lineage_primitives.Packet | dict[str, Any]],
    actor: str,
    *,
    packet_wires: Iterable[dict[str, Any]],
    packets_by_source_port: dict[
        str,
        list[lineage_primitives.Packet | dict[str, Any]],
    ]
    | None = None,
    state: str = "continue",
    invocation_arguments: dict[str, Any] | None = None,
    ports: ProgramExecutionPorts,
) -> dict[str, Any]:
    """Route a Packet collection through the caller's compiled scope."""
    packet_wires = list(packet_wires)
    # An Event Source may dispatch claimed Routes one at a time. If one of
    # those Routes opens an all-arrived input, include the remaining frozen
    # members from the same source before routing any Packet.
    all_arrived_groups = {
        str((wire.get("config") or {}).get("all_arrived_group") or "")
        for wire in packet_wires
        if (wire.get("config") or {}).get("all_arrived")
    }
    all_arrived_inputs = {
        (str(wire.get("target") or ""), str(wire.get("target_port") or "invoke"))
        for wire in packet_wires
        if (wire.get("config") or {}).get("all_arrived")
        and not (wire.get("config") or {}).get("all_arrived_group")
    }
    existing_wire_ids = {str(wire.get("id") or "") for wire in packet_wires}
    for candidate in plan.get("wires") or []:
        if (not isinstance(candidate, dict) or candidate.get("kind") != "route"
                or candidate.get("source") != source_node_id
                or str(candidate.get("id") or "") in existing_wire_ids):
            continue
        config = candidate.get("config") or {}
        candidate_group = str(config.get("all_arrived_group") or "")
        candidate_input = (str(candidate.get("target") or ""), str(candidate.get("target_port") or "invoke"))
        if config.get("all_arrived") and (
            candidate_group in all_arrived_groups and candidate_group
            or candidate_input in all_arrived_inputs and not candidate_group
        ):
            packet_wires.append(candidate)
            existing_wire_ids.add(str(candidate.get("id") or ""))
    dispatch = _PacketDispatch(lineage, plan, source_node_id, event, actor, state, invocation_arguments, ports)
    deliveries: list[dict[str, Any]] = []
    routed_packet_count = (
        sum(len(items) for items in packets_by_source_port.values())
        if packets_by_source_port is not None
        else len(packets)
    )
    batches = list(lineage_program_packet_routing.iter_packet_batches(
        lineage,
        plan,
        source_node_id,
        event,
        packets,
        packet_wires,
        packets_by_source_port,
    ))
    # A loop migration records its cap destination as an ordinary Route. Main
    # routes must run first so their cap decision gates the fallback Route.
    batches.sort(key=lambda batch: bool(batch.config.get("limit_fallback_for")))
    barrier_groups = {}
    for batch in batches:
        if not batch.config.get("all_arrived"):
            continue
        declared_group = str(batch.config.get("all_arrived_group") or "")
        target_port = str(batch.target_port or "invoke")
        group_id = declared_group or f"input:{batch.target_id}:{target_port}"
        key = (group_id, batch.target_id, target_port)
        barrier_groups[key] = {
            "group_id": group_id,
            "target_id": batch.target_id,
            "target_port": target_port,
            "expected_wire_ids": [
                str(wire.get("id") or "")
                for wire in plan.get("wires") or []
                if isinstance(wire, dict)
                and wire.get("kind") == "route"
                and str(wire.get("target") or "") == batch.target_id
                and str(wire.get("target_port") or "invoke") == str(batch.target_port or "invoke")
                and bool((wire.get("config") or {}).get("all_arrived"))
                and str((wire.get("config") or {}).get("all_arrived_group") or "") == declared_group
            ],
        }
    if barrier_groups:
        trigger_paths.freeze_port_barriers(
            dispatch.lineage_id, dispatch.event, list(barrier_groups.values()),
        )
    all_arrived_members: dict[tuple[str, str, str], list[int]] = {}
    for index, batch in enumerate(batches):
        if not batch.config.get("all_arrived"):
            continue
        group = str(batch.config.get("all_arrived_group") or "")
        all_arrived_members.setdefault(
            (group, batch.target_id, str(batch.target_port or "invoke")), []
        ).append(index)
    joined_packets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    joined_batches: dict[tuple[str, str, str], lineage_program_packet_routing.PacketWireBatch] = {}
    joined_wire_ids: dict[tuple[str, str, str], list[str]] = {}
    wires_by_id = {wire["id"]: wire for wire in packet_wires}
    capped_packets: dict[str, dict[str, dict]] = {}
    advanced_groups: set[str] = set()

    def persist_join(batch, packet_items, *, active_dispatch=None):
        active = active_dispatch or dispatch
        if not active.event.payload.get("trigger_path_id"):
            return None
        group = str(batch.config.get("all_arrived_group") or "")
        expected = [
            str(wire.get("id") or "") for wire in plan.get("wires") or []
            if isinstance(wire, dict)
            and wire.get("kind") == "route"
            and str(wire.get("target") or "") == batch.target_id
            and str(wire.get("target_port") or "invoke") == str(batch.target_port or "invoke")
            and bool((wire.get("config") or {}).get("all_arrived"))
            and str((wire.get("config") or {}).get("all_arrived_group") or "") == group
        ]
        result = trigger_paths.record_port_barrier(
            active.lineage_id, active.event,
            group_id=group or f"input:{batch.target_id}:{batch.target_port or 'invoke'}",
            target_id=batch.target_id, target_port=str(batch.target_port or "invoke"),
            expected_wire_ids=expected, wire_id=batch.wire_id, packets=packet_items,
        )
        if result["status"] == "waiting":
            deliveries.append({
                "wire_ids": result["wire_ids"], "status": "waiting_for_packets",
                "target_id": batch.target_id, "target_port": batch.target_port or "invoke",
            })
        elif result["status"] == "already_completed":
            deliveries.append({
                "wire_ids": result["wire_ids"], "status": "completed",
                "reason": "packet_group_already_joined", "target_id": batch.target_id,
            })
        elif result["all_empty"]:
            deliveries.append({
                "wire_ids": result["wire_ids"], "packet_ids": [],
                "status": "completed", "reason": "empty_packet_group",
                "target_id": batch.target_id,
            })
        else:
            joined = active.to_invoke_target_group(batch, result["packets"])
            deliveries.append({
                "wire_ids": result["wire_ids"],
                "packet_ids": [str(packet.get("id") or "") for packet in result["packets"]],
                **joined,
            })
            if str(joined.get("status") or "") in {"failed", "cancelled", "unavailable", "dropped"}:
                settle_empty_resident_outputs(
                    batch.target_id, active.event, settled_empty_input=True,
                )
        return result

    def settle_empty_resident_outputs(
        resident_id, event, seen=None, *, settled_empty_input=False,
    ):
        """Propagate empty input only after its full incoming group is settled."""
        if not str(resident_id).startswith(("resident_", "effect_")) or not event.payload.get("trigger_path_id"):
            return
        visited = set(seen or ())
        if resident_id in visited:
            return
        visited.add(resident_id)
        all_wires = [wire for wire in plan.get("wires") or []
                     if isinstance(wire, dict) and wire.get("kind") == "route"]
        incoming = [wire for wire in all_wires if str(wire.get("target") or "") == resident_id]
        if len(incoming) != 1 and not settled_empty_input:
            return
        outgoing = [wire for wire in all_wires
                    if str(wire.get("source") or "") == resident_id
                    and bool((wire.get("config") or {}).get("all_arrived"))]
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for wire in outgoing:
            config = wire.get("config") or {}
            groups.setdefault((str(config.get("all_arrived_group") or ""),
                               str(wire.get("target") or ""),
                               str(wire.get("target_port") or "invoke")), []).append(wire)
        for (group, target, target_port), source_wires in groups.items():
            for wire in source_wires:
                batches_for_wire = lineage_program_packet_routing.iter_packet_batches(
                    lineage, plan, resident_id, event, [], [wire], None,
                )
                batch = next(batches_for_wire, None)
                if batch is None:
                    continue
                active = replace(dispatch, event=event, source_node_id=resident_id)
                joined = persist_join(batch, [], active_dispatch=active)
                if joined and joined.get("all_empty"):
                    settle_empty_resident_outputs(
                        target, event, visited, settled_empty_input=True,
                    )

    for batch_index, batch in enumerate(batches):
        join_key = None
        if batch.config.get("all_arrived") and batch.target_kind in {"effect", "agent"}:
            join_key = (
                str(batch.config.get("all_arrived_group") or ""),
                batch.target_id,
                str(batch.target_port or "invoke"),
            )
            joined_packets.setdefault(join_key, [])
            joined_batches[join_key] = batch
            joined_wire_ids.setdefault(join_key, []).append(batch.wire_id)
        fallback_group = str(batch.config.get("limit_fallback_for") or "")
        if fallback_group:
            port = wires_by_id[batch.wire_id].get("source_port", "output")
            capped = capped_packets.get(fallback_group, {})
            if port.startswith("output:"):
                # An explicitly selected done port is also a natural exit.
                # At the limit it receives the main branch's selected packets.
                if capped and not batch.packets:
                    redirected = [dict(packet, key=port[7:]) for packet in capped.values()]
                    wire = wires_by_id[batch.wire_id]
                    envelopes = lineage_program_packet_routing.packet_envelopes(
                        wire, dispatch.event, source_node_id,
                        [{key: value for key, value in packet.items()
                          if key not in {"source_wire_id", "id"}}
                         for packet in redirected],
                    )
                    batch = replace(batch, packets=lineage_program_packet_routing.packets_through_valve(
                        envelopes, batch.config.get("valve"),
                    ))
            elif not capped:
                continue
        traversal_group = str(batch.config.get("traversal_group") or "")
        if fallback_group:
            route_event = dispatch.event
        elif not batch.packets:
            route_event = dispatch.event
        elif traversal_group and traversal_group in advanced_groups:
            route_event = dispatch.event
        else:
            route_event = lineage_program_packet_routing.advance_trigger_traversal(
                dispatch.event, batch.wire_id, batch.config.get("max_traversals"),
                traversal_group=traversal_group,
            )
        if route_event is None:
            if traversal_group:
                selected = capped_packets.setdefault(traversal_group, {})
                for packet in batch.packets:
                    selected[packet["id"]] = packet
            dropped = {
                "wire_id": batch.wire_id,
                "status": "dropped",
                "reason": "max_traversals_reached",
                "target_id": batch.target_id,
            }
            if join_key is None:
                deliveries.append(dropped)
            elif (joined_result := persist_join(batch, [])):
                if joined_result.get("all_empty"):
                    settle_empty_resident_outputs(
                        batch.target_id, dispatch.event, settled_empty_input=True,
                    )
                deliveries.append(dropped)
            else:
                joined_wire_ids[join_key][-1:] = [batch.wire_id]
                deliveries.append(dropped)
                if batch_index == all_arrived_members[join_key][-1]:
                    group_dispatch = replace(dispatch, event=route_event or dispatch.event)
                    joined = group_dispatch.to_invoke_target_group(joined_batches[join_key], joined_packets[join_key])
                    deliveries.append({
                        "wire_ids": joined_wire_ids[join_key],
                        "packet_ids": [str(packet.get("id") or "") for packet in joined_packets[join_key]],
                        **joined,
                    })
            continue
        if route_event is not dispatch.event:
            dispatch = replace(dispatch, event=route_event)
            trigger_paths.persist_trigger_context(dispatch.lineage_id, route_event)
        if traversal_group and batch.packets:
            advanced_groups.add(traversal_group)
        if join_key is not None:
            if (joined_result := persist_join(batch, batch.packets)):
                if joined_result.get("all_empty"):
                    settle_empty_resident_outputs(
                        batch.target_id, dispatch.event, settled_empty_input=True,
                    )
                continue
            joined_packets[join_key].extend(batch.packets)
            if batch_index == all_arrived_members[join_key][-1]:
                delivery = dispatch.to_invoke_target_group(joined_batches[join_key], joined_packets[join_key])
                deliveries.append({
                    "wire_ids": joined_wire_ids[join_key],
                    "packet_ids": [str(packet.get("id") or "") for packet in joined_packets[join_key]],
                    **delivery,
                })
                if not joined_packets[join_key]:
                    settle_empty_resident_outputs(batch.target_id, dispatch.event)
        else:
            if not batch.packets:
                settle_empty_resident_outputs(batch.target_id, dispatch.event)
            for packet in batch.packets:
                delivery = dispatch.to_invoke_target(batch, packet)
                deliveries.append({"wire_id": batch.wire_id, "packet_id": str(packet.get("id") or ""), **delivery})
                if str(delivery.get("status") or "") in {"failed", "cancelled", "unavailable", "dropped"}:
                    settle_empty_resident_outputs(batch.target_id, dispatch.event)
    return {
        "deliveries": deliveries,
        "packet_count": routed_packet_count,
    }


def _dispatch_program_packet_to_agent(
    lineage: dict[str, Any],
    target_id: str,
    event: lineage_primitives.LineageEvent,
    invocation: dict[str, Any],
    actor: str,
    *, ports: ProgramExecutionPorts,
) -> dict[str, Any]:
    from contextlib import contextmanager
    from management_common.operation.errors import OperationError
    from ..resident import intake_admission as resident_intake_admission

    lineage_id = str(lineage["lineage_id"])
    current = ports.state.read_lineage(lineage_id, actor=actor)
    wire = next((item for item in _compiled_program(current)["wires"]
                 if item["id"] == invocation.get("source_wire_id")), None)
    if not wire or wire["target"] != target_id:
        return {"status": "dropped", "reason": "route_changed", "target_id": target_id}

    @contextmanager
    def admission():
        with ports.state.lineage_execution_authority(lineage_id):
            latest = ports.state.read_lineage(lineage_id, actor=actor)
            latest_wire = next((item for item in _compiled_program(latest)["wires"] if item["id"] == wire["id"]), None)
            if latest_wire != wire:
                raise OperationError('Lineage route changed before message admission',
                                     code='instruction.conflict', http_status=409, commit_state='not_committed', retryable=False)
            yield

    packet = invocation.get('packet') or {}
    message_id = lineage_program_identity.delivery_message_id(
        lineage_id, event.id, str(wire['id']), target_id, packet_id=str(packet.get('id') or ''),
    )
    def accepted(identity):
        wire_delivery_budget.accept(lineage_id, wire['id'], message_id, identity)
        ports.resident.register_program_agent_invocation(
            lineage_id, target_id, identity, event, wire['id'], actor,
        )

    with resident_intake_admission.bind(target_id, message_id, admission, accepted) as binding:
        return _deliver_packet_to_agent(current, target_id, event, invocation, actor, ports=ports, admission=binding)


def _deliver_packet_to_agent(
    lineage: dict[str, Any], target_id: str, event: lineage_primitives.LineageEvent,
    invocation: dict[str, Any], actor: str, *, ports: ProgramExecutionPorts, admission,
) -> dict[str, Any]:
    target = next(
        (
            node
            for node in lineage.get("nodes") or []
            if isinstance(node, dict)
            and str(node.get("id") or "") == target_id
        ),
        None,
    )
    if not target:
        raise ValueError("Packet Invoke 的普通 Agent 已不存在")
    packet = (
        invocation.get("packet")
        if isinstance(invocation.get("packet"), dict)
        else {}
    )
    immediate_source_id = str(invocation.get("source_id") or "")
    source_node_id = str(
        packet.get("from_node_id") or immediate_source_id
    )
    source_resident_id = str(packet.get("from_resident_id") or "")
    from ..graph.memory import trigger_prompt
    # A duty's trigger-time prompt joins the task of the duty's own wires.
    task = "\n\n".join(filter(None, (
        lineage_primitives.normalize_invocation_prompt(invocation.get("prompt")),
        trigger_prompt(lineage, str(invocation.get("source_wire_id") or ""), target_id),
    )))
    if target.get("control_kind"):
        task = "\n\n".join(filter(None, (task, (target.get("control_settings") or {}).get("semantic_prompt"))))
    prompt = lineage_program_packet_routing.packet_invoke_prompt(
        event,
        source_node_id=source_node_id,
        source_resident_id=source_resident_id,
        routed_by_node_id=immediate_source_id,
        prompt=task,
        packet_id=str(packet.get("id") or ""),
        packet_key=str(packet.get("key") or ""),
        packet=packet,
        include_envelope=_bool(
            invocation.get("include_envelope"),
            False,
        ),
    )
    if not prompt:
        raise ValueError("Packet Invoke 缺少 Prompt")
    source_wire_id = str(invocation.get("source_wire_id") or "")
    delivery_message_id = lineage_program_identity.delivery_message_id(
        str(lineage.get("lineage_id") or ""),
        event.id,
        source_wire_id,
        target_id,
        packet_id=str(packet.get("id") or ""),
    )
    from ..family.familize import facade_speaking_to
    from .event_dispatch_rules import _program_event_delivery_profile
    wire = next((wire for wire in _compiled_program(lineage)["wires"] if wire["id"] == source_wire_id), {})
    lineage_id = str(lineage["lineage_id"])
    receipt = wire_delivery_budget.reserve(
        lineage_id, source_wire_id, delivery_message_id,
        normalize_optional_limit((wire.get("config") or {}).get("max_messages")),
    )
    if receipt["status"] == "limited":
        return {"status": "dropped", "reason": "message_limit_reached", "target_id": target_id}
    profile = _program_event_delivery_profile(event, {"config": wire.get("config") or {}})
    if profile:
        lineage_program_resident_inputs.record_delivery_profile(str(lineage["lineage_id"]), delivery_message_id, profile)
    facade = facade_speaking_to(lineage, target_id)
    expected_execution_id = receipt.get("accepted_message_id")
    if receipt["status"] != "sent":
        try:
            response = ports.resident.send_node_message(
                target, prompt, facade or actor,
                message_id=delivery_message_id,
                input_media=(packet.get("message") or {}).get("content_parts"),
                instruction_context=lineage_instruction_context.resident_context(
                    lineage_id, event, actor, target_id, sender=facade,
                ),
            )
        except Exception as exc:
            if getattr(exc, "commit_state", "unknown") == "not_committed":
                wire_delivery_budget.release(lineage_id, source_wire_id, delivery_message_id)
            raise
        expected_execution_id = resident_message_contract.delivered_message_id(response)
        if not expected_execution_id:
            raise RuntimeError("Packet 已发送，但无法确认目标 Resident job")
    if not admission.accepted:
        # A durable ISA replay can return without re-entering intake. Restore
        # its handoff while serialized with graph edits, using the same ID.
        with admission.guard():
            admission.accept(expected_execution_id)
            admission.accepted = True
    return {
        "status": "sent",
        "target_id": target_id,
        "target_kind": "agent",
        "message_id": expected_execution_id,
    }
