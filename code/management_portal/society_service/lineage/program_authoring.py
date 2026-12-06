"""HATG Program graph authoring and deletion rules.

These functions mutate the in-memory aggregate draft. The caller owns locking,
revision checks, persistence and the post-commit runtime cleanup.
"""
from __future__ import annotations

from typing import Any, Iterable

from . import program as lineage_program, program_bindings as lineage_program_bindings, program_event_scope as lineage_program_event_scope
from .values import _clone_json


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
