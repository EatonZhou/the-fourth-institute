"""Program edits of a Lineage: adding, changing and deleting components and wires, and leaving
exhausted Event sources.
"""

from __future__ import annotations

from typing import Any, Callable

from management_common.limit_contract import normalize_optional_limit

from .program_queries import _compiled_program
from .program_contracts import _program_execution_contract_change
from .values import _clone_json, _safe_actor
from . import program_authoring as lineage_program_authoring
from . import program as lineage_program, program_runtime as lineage_program_runtime
from . import aggregate as lineage_aggregate
from . import state as lineage_state, reads as lineage_reads


def _mutate_lineage_program(
    lineage_id: str,
    payload: dict[str, Any],
    actor: str,
    mutate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    reason: str,
    *,
    full_view: bool = True,
) -> dict[str, Any]:
    """Apply one edit to the program graph; it merges with concurrent edits at commit."""

    actor_id = _safe_actor(actor)
    contract_impact: dict[str, set[str]] = {}
    completion_baselines: list[dict[str, Any]] = []
    with lineage_aggregate.lineage_scope(lineage_id):
        previous = lineage_aggregate.read_lineage(lineage_id, actor=actor)
        lineage_aggregate.ensure_manager(previous, actor_id)
        body = _clone_json(previous)
        program = (
            body.get("program")
            if isinstance(body.get("program"), dict)
            else lineage_program.empty_program()
        )
        result = mutate(body, program)
        body["program"] = program
        lineage_state._require_unchanged_membership(previous, body)
        normalized = lineage_state._normalize_lineage_payload(
            body,
            previous,
            actor_id,
        )
        contract_impact = _program_execution_contract_change(
            previous,
            normalized,
        )
        # Contract fence, persistence, and transient cleanup are one atomic
        # state transition. A newer start must never be able to enqueue a job
        # between the generation bump and cleanup of the old generation.
        with lineage_state._program_contract_authority(lineage_id, contract_impact):
            lineage_state._persist_lineage_state(previous, normalized, reason, placement_request=payload)
            completion_baselines = lineage_state._execute_program_contract_cleanup(
                lineage_id,
                contract_impact,
                previous_lineage=previous,
                current_lineage=normalized,
            )
    lineage_state._establish_resident_completion_baselines(
        lineage_id,
        actor_id,
        completion_baselines,
    )
    response = {"lineage": lineage_reads.get_lineage(lineage_id, actor_id) if full_view else normalized}
    response.update(result)
    return response




def _delete_exhausted_event_sources(lineage_id: str, actor: str) -> list[str]:
    """Delete opted-in sources once graph cleanup can preserve all accepted work."""

    deleted: list[str] = []
    with lineage_aggregate.execution_authority(lineage_id), lineage_aggregate.lineage_scope(lineage_id):
        lineage = lineage_aggregate.read_lineage(lineage_id, actor=actor)
        lineage_aggregate.ensure_manager(lineage, actor)
        candidates = [
            str(component["id"])
            for component in (lineage.get("program") or {}).get("components") or []
            if component.get("kind") == "event_source"
            and (component.get("config") or {}).get("auto_delete_on_exhaustion")
        ]
        for source_id in candidates:
            lineage = lineage_aggregate.read_lineage(lineage_id, actor=actor)
            source = (_compiled_program(lineage).get("event_sources") or {}).get(source_id)
            if not source or not source.get("auto_delete_on_exhaustion"):
                continue
            maximum = normalize_optional_limit(source.get("max_fires"))
            runtime = lineage_program_runtime.read_runtime(lineage_id)
            source_state = (runtime.get("event_sources") or {}).get(source_id) or {}
            if maximum is None or int(source_state.get("fire_count") or 0) < maximum:
                continue
            if maximum and source_state.get("fanout_settled_generation") != int(
                source_state.get("fire_generation") or 0
            ):
                continue
            if source_state.get("pending_scheduled_at"):
                continue
            proposed = _clone_json(lineage)
            removed = lineage_program_authoring.remove_program_graph_objects(proposed["program"], {source_id}, set())
            impact = _program_execution_contract_change(lineage, proposed)
            if any(
                (runtime.get("event_wires", {}).get(wire_id) or {}).get("pending_events")
                for wire_id in impact["invoke_wire_ids"]
            ):
                continue
            def mutate(body: dict[str, Any], program: dict[str, Any]) -> dict[str, Any]:
                return lineage_program_authoring.remove_program_graph_objects(program, {source_id}, set())

            _mutate_lineage_program(
                lineage_id, {}, actor, mutate,
                "Event 触发次数耗尽后自动删除",
            )
            deleted.extend(removed["component_ids"])
    return deleted
