"""What an Effect activation reports: its dispatch result and the latest finished activation."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .effect_script_journal import call_summary
from management_common.database.time import instant, iso_time
from management_common.location_records import located_record
from .program_runtime import _iso_now, _item_id, component_state_transaction
from ..state_store import get_lineage_data_store


EFFECT_CALL_SUMMARY_FIELDS = ("position", "index", "line", "instruction", "instruction_id", "status", "error_code", "script_run_id")


def _effect_call_summary(raw: object) -> list[dict[str, Any]]:
    """The calls of an Effect's latest activation, bounded to the script call limit."""

    from .effect_script import MAX_CALLS

    result: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        entry = {
            name: (int(item.get(name) or 0) if name in {"index", "line"} else str(item.get(name) or "")[:200])
            for name in EFFECT_CALL_SUMMARY_FIELDS
            if name in item
        }
        result.append(entry)
        if len(result) >= MAX_CALLS:
            break
    return result


def effect_result_projection(
    lineage_id: str,
    effect_id: str,
    *,
    status: str,
    outputs: dict[str, Any] | None = None,
    instruction_id: str = "",
    instruction: str = "",
    error: str = "",
    calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the dispatch result; the Effect journal owns terminal persistence."""

    clean_effect_id = _item_id(effect_id, field="Program Effect id")
    clean_status = str(status or "").strip().lower()
    if clean_status not in {"executed", "failed"}:
        raise ValueError("Program Effect execution status is invalid")
    projection = {
        "status": clean_status,
        "at": _iso_now(),
        "instruction_id": str(instruction_id or "").strip(),
        "instruction": str(instruction or "").strip(),
        "outputs": deepcopy(outputs) if isinstance(outputs, dict) else {},
        "calls": _effect_call_summary(calls),
    }
    diagnostic = str(error or "").strip()
    if diagnostic:
        projection["error"] = diagnostic[:1000]
    return deepcopy(projection)


def record_latest_effect(lineage_id, effect_id, step_id, status, finished_at):
    at = instant(finished_at)
    with component_state_transaction(lineage_id, effect_id) as state:
        previous = state.get("latest_effect") or {}
        if not previous or (at, step_id) >= (instant(previous["finished_at"]), previous["step_id"]):
            state["latest_effect"] = {
                "finished_at": iso_time(at), "step_id": step_id,
                "status": {"succeeded": "completed", "timed_out": "failed"}.get(status, status),
            }


def effect_runtime_view(
    lineage_id: str,
    effect_ids: list[str] | tuple[str, ...] | set[str],
) -> dict[str, dict[str, Any]]:
    """Read durable controls and the latest completed Effect activation."""
    ids = [_item_id(value, field="Effect id") for value in effect_ids]
    if not ids:
        return {}
    with get_lineage_data_store().database.read_current() as connection:
        rows = connection.execute(
            "SELECT o.key AS node_id,o.payload AS checkpoint_json,s.step_id,s.trigger_path_id,"
            "s.status,s.finished_at,s.result_json FROM lineage_program_work o LEFT JOIN trigger_path_steps s "
            "ON s.step_id=o.payload #>> '{latest_effect,step_id}' "
            "WHERE o.lineage_id=%s AND o.collection='component_states' AND o.key=ANY(%s)", (lineage_id, ids),
        ).fetchall()
    states = {row["node_id"]: located_record(row["checkpoint_json"]) for row in rows}
    result = {}
    for row in rows:
        if not row["step_id"]:
            continue
        record = located_record(row["result_json"])
        calls = call_summary(record)
        last = calls[-1] if calls else {}
        failed = row["status"] == "failed"
        result[row["node_id"]] = {
            "status": "failed" if failed else "cancelled" if row["status"] == "cancelled" else "executed",
            "step_id": row["step_id"],
            "trigger_path_id": row["trigger_path_id"],
            "at": iso_time(row["finished_at"]),
            "instruction_id": last.get("instruction_id", ""),
            "instruction": last.get("instruction", ""),
            "outputs": record.get("outputs") or {},
            "calls": _effect_call_summary(calls),
        }
        if failed:
            result[row["node_id"]]["error"] = str((record.get("outputs") or {}).get("diagnostic") or record.get("failure") or "")[:1000]
    for effect_id in ids:
        state = states.get(effect_id, {})
        paused = bool(state.get("paused"))
        result.setdefault(effect_id, {}).update(
            paused=paused, state="paused" if paused else "active", paused_at=str(state.get("paused_at") or ""),
        )
    return result
