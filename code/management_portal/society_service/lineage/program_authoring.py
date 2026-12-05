"""HATG Program graph authoring and deletion rules.

These functions mutate the in-memory aggregate draft. The caller owns locking,
revision checks, persistence and the post-commit runtime cleanup.
"""
from __future__ import annotations

import secrets
from typing import Any, Iterable

from . import program as lineage_program, program_bindings as lineage_program_bindings, program_event_scope as lineage_program_event_scope, program_vocabulary as lineage_program_vocabulary
from .values import _clone_json, _text

# A new Effect delivers its input to the Resident wired to "target"; the
# Portal primitive card creates the same config (lineage_program.js).
DEFAULT_EFFECT_CONFIG = {"script": 'DeliverMessage resident_id="${endpoint.target}"', "endpoints": ["target"]}


def new_component_details(payload: dict[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    kind = _text(payload.get("kind"), 32).lower()
    if kind not in lineage_program_vocabulary.PROGRAM_COMPONENT_KINDS:
        raise ValueError("未知的 HATG 程序组件类型")
    component_id = f"{kind}_{secrets.token_hex(6)}"
    title = _text(payload.get("title"), 120) or {
        "event_source": "新 Event", "effect": "新 Effect", "seed": "新 Seed", "blackboard": "新黑板",
    }[kind]
    defaults = {
        "event_source": {"event_type": lineage_program_vocabulary.DEFAULT_EVENT_SOURCE_TYPE},
        "effect": DEFAULT_EFFECT_CONFIG,
        "seed": {},
        "blackboard": {},
    }
    config = (
        _clone_json(payload.get("config"))
        if isinstance(payload.get("config"), dict)
        else _clone_json(defaults[kind])
    )
    return kind, component_id, title, config


def component_patch(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    component_id = _text(payload.get("component_id"), 110).lower()
    requested = _clone_json(
        payload.get("component") if isinstance(payload.get("component"), dict) else {}
    )
    unknown = sorted(set(requested) - {"title", "client_key", "x", "y", "config"})
    if unknown:
        raise ValueError("Program component patch 不接受字段：" + "、".join(unknown))
    return component_id, requested







def wire_request(
    payload: dict[str, Any], operation: str
) -> tuple[dict[str, Any], str, str]:
    requested = payload.get("wire") if isinstance(payload.get("wire"), dict) else payload
    requested_id = _text(payload.get("wire_id") or requested.get("id"), 110).lower()
    normalized_operation = _text(operation, 16).lower() or "upsert"
    if normalized_operation not in {"create", "update", "upsert"}:
        raise ValueError("未知的 Program wire 保存操作")
    if normalized_operation == "update" and not requested_id:
        raise ValueError("ApplyLineageChanges 更新连线需要连线 ID")
    return requested, requested_id, normalized_operation





def delete_program_objects_with_observer_dependents(
    program: dict[str, Any],
    *,
    component_ids: Iterable[str] = (),
    wire_ids: Iterable[str] = (),
) -> dict[str, list[str]]:
    """Delete graph objects and explicit runtime watchers that target them."""

    wires = [
        wire
        for wire in program.get("wires") or []
        if isinstance(wire, dict)
    ]
    removed_component_ids = {
        str(component_id) for component_id in component_ids if str(component_id)
    }
    removed_wire_ids = {
        str(wire_id) for wire_id in wire_ids if str(wire_id)
    }
    while True:
        previous = (len(removed_component_ids), len(removed_wire_ids))
        removed_wire_ids.update(
            str(wire.get("id") or "")
            for wire in wires
            if removed_component_ids
            & {
                str(wire.get("source") or ""),
                str(wire.get("target") or ""),
            }
        )
        for wire in wires:
            if str(wire.get("kind") or "") != "watch":
                continue
            source_id = str(wire.get("source") or "")
            target_id = str(wire.get("target") or "")
            if not (
                target_id in removed_component_ids
                or target_id in removed_wire_ids
            ):
                continue
            removed_component_ids.add(source_id)
        if previous == (len(removed_component_ids), len(removed_wire_ids)):
            break
    return remove_program_graph_objects(
        program, removed_component_ids, removed_wire_ids,
    )


def remove_program_graph_objects(
    program: dict[str, Any],
    removed_component_ids: set[str],
    removed_wire_ids: set[str],
) -> dict[str, list[str]]:
    """Remove exact objects and dangling references, including Block membership."""

    components = program.get("components") or []
    wires = program.get("wires") or []
    while True:
        previous_count = len(removed_wire_ids)
        removed_ids = removed_component_ids | removed_wire_ids
        removed_wire_ids.update(
            str(wire.get("id") or "")
            for wire in wires
            if removed_ids & {str(wire.get("source") or ""), str(wire.get("target") or "")}
        )
        if len(removed_wire_ids) == previous_count:
            break
    program["components"] = [
        component
        for component in components
        if str(component.get("id") or "") not in removed_component_ids
    ]
    program["wires"] = [
        wire
        for wire in wires
        if str(wire.get("id") or "") not in removed_wire_ids
    ]
    return {
        "component_ids": sorted(removed_component_ids),
        "wire_ids": sorted(removed_wire_ids),
    }


def remove_program_components(
    body: dict[str, Any], program: dict[str, Any], component_ids: set[str],
) -> dict[str, list[str]]:
    components = {str(item["id"]): item for item in program.get("components") or []}
    if component_ids - components.keys():
        raise KeyError("program component not found")
    return delete_program_objects_with_observer_dependents(program, component_ids=component_ids)



def create_component(
    body: dict[str, Any],
    program: dict[str, Any],
    *,
    component_id: str,
    kind: str,
    title: str,
    payload: dict[str, Any],
    requested_config: dict[str, Any],
) -> dict[str, Any]:
    component = {
        "id": component_id,
        "kind": kind,
        "title": title,
        "client_key": payload.get("client_key"),
        "created_by_principal_id": payload.get(
            "created_by_principal_id"
        ),
        "x": payload.get("x"),
        "y": payload.get("y"),
        "config": requested_config,
    }
    program.setdefault("components", []).append(component)
    return {"component_id": component_id}


def update_component(
    body: dict[str, Any],
    program: dict[str, Any],
    *,
    component_id: str,
    requested: dict[str, Any],
    requested_endpoint_reference_ids: dict[str, Any] | None,
    requested_watch_subject: dict[str, Any] | None,
) -> dict[str, Any]:
    existing = next(
        (
            component
            for component in program.get("components") or []
            if isinstance(component, dict)
            and str(component.get("id") or "") == component_id
        ),
        None,
    )
    if not existing:
        raise KeyError("program component not found")
    if existing.get("client_key") and "client_key" in requested:
        if requested["client_key"] and requested["client_key"] != existing["client_key"]:
            raise ValueError("Program component client_key 一旦设置便不能修改")
        requested = {**requested, "client_key": existing["client_key"]}
    kind = str(existing.get("kind") or "")
    effective_watch_subject = requested_watch_subject
    existing.update(requested)
    existing["id"] = component_id
    existing["kind"] = kind
    if (
        kind == "event_source"
        and effective_watch_subject is None
        and lineage_program_event_scope._component_resident_scope(existing) != "watched"
    ):
        # Watching the Lineage or all of Portal replaces the Watch wires.
        effective_watch_subject = {"kind": "resident", "ids": []}
    transitions: list[dict[str, Any]] = []
    if kind == "effect":
        transitions.append(lineage_program_bindings.reconcile_effect_endpoints(program, component_id))
    if kind == "effect" and requested_endpoint_reference_ids is not None:
        transitions.append(
            lineage_program_bindings.reconcile_effect_endpoint_bindings(
                program,
                component_id,
                requested_endpoint_reference_ids,
                lineage_resident_ids=(
                    str(node.get("id") or "")
                    for node in body.get("nodes") or []
                    if isinstance(node, dict)
                ),
            )
        )
    if kind == "event_source" and effective_watch_subject is not None:
        transitions.append(
            lineage_program_bindings.reconcile_event_source_watch_binding(
                program,
                component_id,
                effective_watch_subject,
                lineage_resident_ids=(
                    str(node.get("id") or "")
                    for node in body.get("nodes") or []
                    if isinstance(node, dict)
                ),
            )
        )
    return {
        "component_id": component_id,
        "created_wire_ids": [
            wire_id
            for transition in transitions
            for wire_id in transition.get("created_wire_ids", [])
        ],
        "updated_wire_ids": [
            wire_id
            for transition in transitions
            for wire_id in transition.get("updated_wire_ids", [])
        ],
        "removed_wire_ids": list(
            dict.fromkeys(
                wire_id
                for transition in transitions
                for wire_id in transition.get("removed_wire_ids", [])
            )
        ),
    }


def save_wire(
    body: dict[str, Any],
    program: dict[str, Any],
    *,
    requested: dict[str, Any], requested_id: str, normalized_operation: str,
) -> dict[str, Any]:
    wires = program.setdefault("wires", [])
    existing = next(
        (
            wire
            for wire in wires
            if isinstance(wire, dict)
            and str(wire.get("id") or "") == requested_id
        ),
        None,
    )
    if normalized_operation == "create" and existing:
        raise ValueError("ApplyLineageChanges 创建连线不能覆盖已有连线")
    if normalized_operation == "update" and not existing:
        raise KeyError("program wire not found")
    existing_client_key = str(
        (existing or {}).get("client_key") or ""
    )
    requested_client_key = str(
        requested.get("client_key") or ""
    )
    if (
        existing_client_key
        and requested_client_key
        and requested_client_key != existing_client_key
    ):
        raise ValueError("Program wire client_key 一旦设置便不能修改")
    wire_id = (
        requested_id
        or _text(requested.get("id"), 110).lower()
        or f"wire_{secrets.token_hex(6)}"
    )
    wire = {
        **(existing if isinstance(existing, dict) else {}),
        **requested,
        "id": wire_id,
        "client_key": requested_client_key or existing_client_key,
        "kind": _text(
            requested.get("kind")
            or (existing or {}).get("kind"),
            32,
        ).lower(),
    }
    if existing:
        existing.clear()
        existing.update(wire)
    else:
        wires.append(wire)
    return {"wire_id": wire_id}



def program_seed_component_ids(raw_program: object) -> set[str]:
    program = raw_program if isinstance(raw_program, dict) else {}
    return {
        str(component.get("id") or "")
        for component in program.get("components") or []
        if (
            isinstance(component, dict)
            and str(component.get("kind") or "") == "seed"
            and str(component.get("id") or "")
        )
    }


def program_without_resident_references(
    raw_program: object,
    resident_ids: set[str],
) -> dict[str, Any]:
    program = _clone_json(
        raw_program
        if isinstance(raw_program, dict)
        else lineage_program.empty_program()
    )

    # Watchboard components belong to the exact Resident encoded by their
    # stable installation keys. They have no Resident wire endpoints, so
    # endpoint cleanup alone cannot delete the installed command graph.
    from .. import watchboard_lineage

    removed_component_ids = {
        str(item["id"])
        for resident_id in resident_ids
        for item in watchboard_lineage.components(
            {"resident_id": resident_id}, {"program": program},
        )
    }
    resident_wire_ids = {
        str(wire.get("id") or "")
        for wire in program.get("wires") or []
        if resident_ids & {str(wire.get("source") or ""), str(wire.get("target") or "")}
    }
    # Ordinary Seeds stay; only removed relations and their observer
    # dependents disappear, using the same closure as component deletion.
    delete_program_objects_with_observer_dependents(
        program, component_ids=removed_component_ids, wire_ids=resident_wire_ids,
    )
    return program
