"""Queries over a compiled Lineage Program and its typed graph.

Changes to graph ownership and route discovery belong here.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from . import program_compilation as lineage_program_compilation


def _compiled_program(lineage: dict[str, Any]) -> dict[str, Any]:
    return lineage_program_compilation.compile_program(
        lineage.get("program"),
        lineage.get("nodes") or [],
    )


def resident_route_config(lineage: dict[str, Any], wire_id: str) -> dict[str, Any]:
    """Resolve one Route in the compiled graph while its caller holds authority."""
    residents = {node["id"] for node in lineage.get("nodes") or []}
    for wire in _compiled_program(lineage)["wires"]:
        if wire["id"] == wire_id and wire["kind"] == "route" and wire["target"] in residents:
            return wire.get("config") or {}
    raise ValueError("只能重置指向 Resident 的 Route 发送次数")


def _plan_packet_wires(plan: dict[str, Any], source_id: str) -> list[dict[str, Any]]:
    return [
        wire
        for wire in plan.get("wires") or []
        if (
            isinstance(wire, dict)
            and str(wire.get("kind") or "") == "route"
            and str(wire.get("source") or "") == source_id
        )
    ]


def _program_packet_wires(
    lineage: dict[str, Any],
    source_id: str,
) -> list[dict[str, Any]]:
    """Packet wires leaving one Resident or operator, instance ports resolved."""

    return _plan_packet_wires(_compiled_program(lineage), source_id)






def _program_effect_resident_ids(effect: dict[str, Any]) -> list[str]:
    """Residents an Effect's named endpoints point at, in endpoint order."""

    endpoints = effect.get("endpoints") if isinstance(effect.get("endpoints"), dict) else {}
    result: list[str] = []
    for name in effect.get("endpoint_names") or list(endpoints):
        resident_id = str(endpoints.get(name) or "")
        if resident_id.startswith("resident_") and resident_id not in result:
            result.append(resident_id)
    return result


