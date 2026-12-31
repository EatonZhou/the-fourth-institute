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
          JOIN families f ON f.family_id=facade.family_id AND f.lineage_id=request.lineage_id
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


_NAMED = "SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]) q(lineage_id,facade_id,source_message_id)"


def route_progress(lineage_id, facade_id, message_ids, *, review=False):
    rows = route_progress_many([(lineage_id, facade_id, mid) for mid in message_ids], review=review)
    return {mid: value for (_, mid), value in rows.items()}


def route_progress_many(requests, *, review=False):
    """Each holding facade has its own namespace, even when input IDs coincide."""
    if not requests:
        return {}
    trigger, states = ("route_review", ["queued", "running"]) if review else ("route", ["failed"])
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            f"""SELECT DISTINCT ON (task.facade_id, task.source_message_id)
                       task.facade_id, task.source_message_id, task.created_at, child.error_json,child.state
                  FROM ({_tasks_sql(_NAMED)}) task
                  JOIN conversation_input_states child ON child.resident_id=task.target_id
                       AND child.message_id=task.message_id
                 WHERE task.trigger=%s AND (NOT %s OR child.state=ANY(%s))
                 ORDER BY task.facade_id, task.source_message_id, task.created_at DESC NULLS LAST, task.message_id DESC""",
            (*map(list, zip(*requests)), trigger, review, states),
        ).fetchall()
    return {(row["facade_id"], row["source_message_id"]): ({"state": "scope_review"} if review else
            {"state": "failed", "error": located_record(row["error_json"]), "attempt_at": iso_time(row["created_at"])})
            for row in rows if row["state"] in states}


def task_targets(lineage_id: str, facade_id: str, message_ids: list[str]) -> list[dict]:
    if not message_ids:
        return []
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            f"""SELECT DISTINCT message_id,target_id,source_message_id FROM ({_tasks_sql(_NAMED)}) receipts""",
            ([lineage_id] * len(message_ids), [facade_id] * len(message_ids), message_ids),
        ).fetchall()
    return [{"message_id": row["message_id"], "target": row["target_id"],
             "facts": {"message_id": row["source_message_id"]}} for row in rows]


def routing_finished_without_relay(lineage_id, facade_id, message_ids):
    """A completed routing task alone proves neither delivery nor a pending handoff."""
    if not message_ids:
        return set()
    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            f"""SELECT task.source_message_id
                FROM ({_tasks_sql(_NAMED)}) task
                JOIN conversation_input_states parent ON parent.resident_id=task.facade_id
                    AND parent.message_id=task.source_message_id AND parent.state='queued'
                LEFT JOIN conversation_input_states child ON child.resident_id=task.target_id
                     AND child.message_id=task.message_id
                WHERE task.created_at >= date_trunc('second', parent.updated_at)
                  AND (child.updated_at IS NULL OR child.updated_at >= parent.updated_at)
                GROUP BY task.source_message_id
                HAVING bool_and(child.state='completed' AND child.message_id IS NOT NULL)
                   AND bool_or(task.trigger='route')""",
            ([lineage_id] * len(message_ids), [facade_id] * len(message_ids), message_ids),
        ).fetchall()
    return {row["source_message_id"] for row in rows}
