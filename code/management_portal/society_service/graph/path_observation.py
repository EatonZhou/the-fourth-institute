"""Paged graph observations join execution and effect owners without copying facts."""
from __future__ import annotations

from management_portal.execution import transaction_facts

from management_common.database.time import decode_times
from management_common.location_records import located_record
from typing import Any
from . import paths as trigger_paths


def decode_path(row):
    path = decode_times(row, {"occurred_at", "finished_at"})
    work = located_record(path.pop("work") or {})
    path["input"] = located_record(path.pop("input_json"))
    path["result"] = located_record(path.pop("result_json"))
    if path["status"] == "active":
        path["revision"] = work.get("revision", path["revision"])
        path["result"] = work.get("result", path["result"])
        path["deliveries"] = list(work.get("deliveries", {}).values())
    return path, work


def history(connection, lineage_id, identity, *, limit=None, offset=0):
    row = connection.execute(
        "SELECT p.*,w.checkpoint_json AS work FROM trigger_paths p "
        "LEFT JOIN trigger_path_work w USING(trigger_path_id) WHERE p.trigger_path_id=%s AND p.lineage_id=%s",
        (identity, lineage_id),
    ).fetchone()
    if not row:
        return None
    path, work = decode_path(row)
    joins = (f" FROM trigger_path_steps s JOIN {transaction_facts.input_facts()} i ON i.message_id=s.input_message_id "
             f"JOIN {transaction_facts.execution_facts()} e ON e.execution_id=i.execution_id AND e.agent_id=s.node_id "
             "WHERE s.trigger_path_id=%s AND s.kind='resident'")
    executions = ("SELECT DISTINCT e.execution_id,e.agent_id,e.status,e.created_at,e.started_at,e.finished_at,"
                  "e.final_message_id" + joins)
    rank = connection.execute(
        "SELECT coalesce(sum(CASE status WHEN 'preparing' THEN 0 WHEN 'queued' THEN 1 "
        "WHEN 'running' THEN 2 ELSE 3 END),0) AS value FROM (" + executions + ") e", (identity,),
    ).fetchone()["value"]
    path["cursor"] = path["revision"] + rank
    result = {"path": path}

    def decode_step(row):
        step = decode_times(row, {"created_at", "started_at", "finished_at"})
        step["checkpoint"] = work.get("steps", {}).get(step["step_id"], {}).get("checkpoint", {})
        step["result"] = located_record(step.pop("result_json"))
        return step

    queries = {
        "steps": ("SELECT * FROM trigger_path_steps WHERE trigger_path_id=%s ORDER BY created_at,step_id", decode_step),
        "edges": ("SELECT source_step_id,step_id AS target_step_id,wire_id FROM trigger_path_steps "
                  "WHERE trigger_path_id=%s AND source_step_id IS NOT NULL ORDER BY source_step_id,step_id", dict),
        "execution_links": ("SELECT DISTINCT s.step_id,e.execution_id" + joins + " ORDER BY s.step_id,e.execution_id", dict),
        "executions": (executions + " ORDER BY e.created_at,e.execution_id",
                       lambda row: decode_times(row, {"created_at", "started_at", "finished_at"})),
    }
    for field, (query, decode) in queries.items():
        rows = connection.execute(query + " LIMIT %s OFFSET %s",
                                  (identity, limit + 1 if limit is not None else None, offset)).fetchall()
        result[field] = {"items": [decode(row) for row in rows[:limit]],
                         "next_offset": offset + limit if limit is not None and len(rows) > limit else None}
    return result


def observe(lineage_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    identity = str(payload.get("trigger_path_id") or "")
    offset = int(payload.get("offset", 0))
    limit = int(payload.get("limit", 50))
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("Invalid Trigger Path page")
    if not identity:
        return trigger_paths.list_paths(lineage_id, limit=limit, cursor=payload.get("cursor"),
                                        resident_id=str(payload.get("resident_id") or ""),
                                        instruction_id=str(payload.get("instruction_id") or ""))
    artifact_key = str(payload.get("artifact_activation_key") or "")
    # One read snapshot keeps the pages, owner states and watch cursor consistent.
    with trigger_paths.data_store().database.snapshot() as connection:
        result = history(connection, lineage_id, identity, limit=limit, offset=offset)
        if result is None:
            raise KeyError(identity)
        steps = result["steps"]["items"]
        keys = [s["activation_key"] for s in steps if s["kind"] == "effect" and s["status"] not in trigger_paths.TERMINAL]
        current = {r["activation_key"]: located_record(r["checkpoint_json"]) for r in connection.execute(
            "SELECT activation_key,checkpoint_json FROM effect_work WHERE lineage_id=%s AND activation_key=ANY(%s)",
            (lineage_id, keys),
        ).fetchall()} if keys else {}
        if artifact_key:
            artifact = connection.execute(
                "SELECT result_json FROM trigger_path_steps WHERE trigger_path_id=%s AND kind='effect' AND activation_key=%s",
                (identity, artifact_key),
            ).fetchone()
            if artifact is None:
                raise KeyError(artifact_key)
            outputs = located_record(artifact["result_json"]).get("outputs") or {}
    from .disposition import can_resolve
    for step in steps:
        if step["activation_key"] in current:
            step["current"] = current[step["activation_key"]]
            step["resolution_required"] = can_resolve(lineage_id, step["activation_key"], step["current"])
    if artifact_key:
        from .artifacts import ArtifactStore
        result["artifact_output"] = ArtifactStore().read(lineage_id, artifact_key, outputs["artifact"]) if "artifact" in outputs else outputs
    return result
