"""Router and Steward inputs that carry a facade request, found by their business reference."""
from __future__ import annotations

from management_common.location_records import located_record
from management_common.database.time import iso_time
from management_portal.execution.transaction_facts import message_business_refs

from ..state_store import get_lineage_data_store


def _tasks_sql(requests: str) -> str:
    """Resolve exact references from named facade requests and the current Family roster."""
    return f"""
        SELECT f.lineage_id, task.message_id, holder.resident_id AS target_id,
               facade.resident_id AS facade_id, request.source_message_id,
               CASE holder.role WHEN 'router' THEN 'route' ELSE 'route_review' END AS trigger,
               task.created_at
          FROM ({requests}) request
          JOIN family_residents facade ON facade.role='facade' AND facade.resident_id=request.facade_id
          JOIN families f ON f.family_id=facade.family_id
          JOIN family_residents holder ON holder.family_id=f.family_id AND holder.role IN ('router','steward')
          CROSS JOIN LATERAL (SELECT CASE holder.role WHEN 'router' THEN 'family-route/'
                                      ELSE 'family-review/' END || facade.resident_id ||
                                      '/message/' || request.source_message_id AS ref) lookup
          JOIN LATERAL (
              SELECT message_id, created_at FROM {message_business_refs()} placed
               WHERE placed.business_ref=lookup.ref AND placed.resident_id=holder.resident_id
              UNION
              SELECT message_id, accepted_at FROM resident_mailbox
               WHERE message_json->>'business_ref'=lookup.ref AND resident_id=holder.resident_id
          ) task ON TRUE
    """


_NAMED = "SELECT %s::text AS facade_id, unnest(%s::text[]) AS source_message_id"


def route_progress(lineage_id, facade_id, message_ids, *, review=False):
    if not message_ids:
        return {}
    trigger, states = ("route_review", ["queued", "running"]) if review else ("route", ["failed"])
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            f"""SELECT DISTINCT ON (task.source_message_id) task.source_message_id, task.created_at,
                       child.error_json,child.state
                  FROM ({_tasks_sql(_NAMED)}) task
                  JOIN conversation_input_states child ON child.resident_id=task.target_id
                       AND child.message_id=task.message_id
                 WHERE task.lineage_id=%s AND task.trigger=%s AND (NOT %s OR child.state=ANY(%s))
                 ORDER BY task.source_message_id, task.created_at DESC NULLS LAST, task.message_id DESC""",
            (facade_id, list(message_ids), lineage_id, trigger, review, states),
        ).fetchall()
    return {row["source_message_id"]: ({"state": "scope_review"} if review else
            {"state": "failed", "error": located_record(row["error_json"]), "attempt_at": iso_time(row["created_at"])})
            for row in rows if row["state"] in states}


def task_targets(lineage_id: str, facade_id: str, message_ids: list[str]) -> list[dict]:
    if not message_ids:
        return []
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            f"""SELECT DISTINCT message_id,target_id,source_message_id FROM ({_tasks_sql(_NAMED)}) receipts
                WHERE lineage_id=%s AND facade_id=%s AND source_message_id=ANY(%s)""",
            (facade_id, message_ids, lineage_id, facade_id, message_ids),
        ).fetchall()
    return [{"message_id": row["message_id"], "target": row["target_id"],
             "facts": {"message_id": row["source_message_id"]}} for row in rows]
