"""Read paths and their linked execution facts in one snapshot."""
from management_portal.execution import transaction_facts
from management_common.database.time import decode_times
from management_common.location_records import located_record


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
