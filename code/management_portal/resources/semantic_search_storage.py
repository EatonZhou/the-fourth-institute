"""Saved search results and the projection of their current task generation."""

from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from management_common.database.time import instant, epoch_seconds
from management_common.portal.database import _database_schema
from management_common.tasks import store as tasks
from management_common.tasks.attempts import current_attempt
from .semantic_search_runs import SearchRunSuperseded

KIND = "semantic-search"
TEXT = (
    "surface",
    "search_kind",
    "execution_contract",
    "query",
    "notes",
    "query_interpretation",
    "message_id",
    "project",
)
JSON = ("results", "refresh_skip_paper_ids", "input_failure")
PROGRESS = (
    "step",
    "progress",
    "batch_count",
    "completed_batch_count",
    "observation_pending",
)
COLUMNS = {
    **dict.fromkeys(TEXT, "TEXT"),
    "deleted": "BOOLEAN",
    "current_task_id": "TEXT NOT NULL",
    **{key + "_json": "JSONB" for key in JSON},
}
DDL = (
    "CREATE TABLE IF NOT EXISTS jobs (search_id TEXT PRIMARY KEY,"
    + ",".join(key + " " + kind for key, kind in COLUMNS.items())
    + ");CREATE INDEX IF NOT EXISTS search_surface ON jobs(surface,search_id);"
)

TERMINAL = {
    "done": "succeeded",
    "error": "failed",
    "cancelled": "cancelled",
    "deleted": "cancelled",
}


def table():
    return f'"{_database_schema("business_tasks")}".tasks'


def task_id(search_id, generation):
    return f"{search_id}:{generation}"


def select_rows():
    return f"""SELECT j.*, t.state,t.actor,t.progress AS task_progress,t.last_error,
             t.payload->>'creator' AS creator,t.payload->>'run_generation' AS run_generation,t.created_at,t.updated_at,
             t.payload->>'search_created_at' AS search_created_at,
             t.payload->>'refreshed_at' AS refreshed_at,t.attempts
             FROM jobs j JOIN {table()} t ON t.kind='semantic-search' AND t.task_id=j.current_task_id"""


def decode(row):
    if row is None:
        return None
    record = {k: row[k] for k in (*TEXT, "deleted", "search_id") if row[k] is not None}
    record.update({k: row[k + "_json"] for k in JSON if row[k + "_json"] is not None})
    record.update(row["task_progress"])
    if record.get("deleted"):
        # The search is gone even if its worker still holds the cancellation lease.
        record.update(step="deleted", progress=100)
    state = row["state"]
    record["status"] = (
        "deleted"
        if record.get("deleted")
        else {
            "queued": "running"
            if row["attempts"] or record.get("observation_pending")
            else "queued",
            "running": "running",
            "expiring": "running",
            "succeeded": "done",
            "failed": "error",
            "cancelled": "cancelled",
        }[state]
    )
    record.update(
        run_generation=int(row["run_generation"]),
        error=row["last_error"],
        created_by=row["creator"] or row["actor"],
        created_at=epoch_seconds(
            instant(row["search_created_at"]) or row["created_at"]
        ),
        updated_at=epoch_seconds(row["updated_at"]),
        result_count=len(record.get("results") or []),
    )
    if row["refreshed_at"]:
        record["refreshed_at"] = epoch_seconds(instant(row["refreshed_at"]))
    return record


def save(connection, record):
    fields = {
        *TEXT,
        *JSON,
        *PROGRESS,
        "search_id",
        "created_at",
        "updated_at",
        "refreshed_at",
        "created_by",
        "task_actor",
        "result_count",
        "run_generation",
        "status",
        "error",
        "deleted",
    }
    if unknown := record.keys() - fields:
        raise ValueError("Unknown search fields: " + ", ".join(sorted(unknown)))
    search = record["search_id"]
    generation = int(record.get("run_generation") or 0)
    identity = task_id(search, generation)
    existing = connection.execute(
        f"SELECT state, progress, cancel_requested_at, lease_owner, attempts, lease_until>clock_timestamp() AS leased FROM {table()} WHERE kind=%s AND task_id=%s FOR UPDATE",
        (KIND, identity),
    ).fetchone()
    attempt = current_attempt()
    if (
        attempt
        and attempt["kind"] == KIND
        and (
            not existing
            or attempt["task_id"] != identity
            or not existing["leased"]
            or existing["cancel_requested_at"] is not None
            or (attempt["lease_owner"], attempt["attempts"])
            != (existing["lease_owner"], existing["attempts"])
        )
    ):
        raise SearchRunSuperseded("search task lease expired")
    if not existing:
        created = instant(record.get("created_at")) or datetime.now(timezone.utc)
        payload = {
            "search_id": search,
            "surface": record["surface"],
            "run_generation": generation,
            "search_created_at": created.isoformat(),
            "creator": record.get("created_by", ""),
        }
        if record.get("refreshed_at"):
            payload["refreshed_at"] = instant(record["refreshed_at"]).isoformat()
        tasks.enqueue(
            connection,
            kind=KIND,
            task_id=identity,
            payload=payload,
            subject=search,
            actor=record.get("task_actor", record.get("created_by", "")),
        )
    row = {k: record.get(k) for k in TEXT}
    row.update(current_task_id=identity, deleted=record.get("deleted"))
    row.update({k + "_json": Jsonb(record[k]) if k in record else None for k in JSON})
    cursor = connection.execute(
        "INSERT INTO jobs (search_id,"
        + ",".join(row)
        + ") VALUES ("
        + ",".join(["%s"] * (len(row) + 1))
        + ") ON CONFLICT(search_id) DO UPDATE SET "
        + ",".join(key + "=excluded." + key for key in row)
        + " WHERE jobs.surface=excluded.surface AND ROW("
        + ",".join("jobs." + k for k in row)
        + ") IS DISTINCT FROM ROW("
        + ",".join("excluded." + k for k in row)
        + ")",
        (search, *row.values()),
    )
    if (
        not cursor.rowcount
        and not connection.execute(
            "SELECT 1 FROM jobs WHERE search_id=%s AND surface=%s",
            (search, record["surface"]),
        ).fetchone()
    ):
        raise ValueError("Search ID already belongs to another surface")
    progress = {k: record[k] for k in PROGRESS if k in record}
    terminal = TERMINAL.get(record.get("status"))
    if record.get("deleted") and existing:
        if existing["state"] not in ("failed", "succeeded", "cancelled"):
            tasks.request_cancel(connection, KIND, identity)
        return
    if attempt and not terminal and not record.get("error"):
        tasks.update_progress(
            connection,
            attempt,
            progress,
            force=progress.get("step") != existing["progress"].get("step"),
        )
        return
    connection.execute(
        f"""UPDATE {table()} SET progress=%s,last_error=%s,updated_at=now(),
        cancel_requested_at=CASE WHEN %s THEN coalesce(cancel_requested_at,now()) ELSE cancel_requested_at END,
        state=coalesce(%s,state),ended_at=CASE WHEN %s THEN coalesce(ended_at,now()) ELSE ended_at END,
        lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
        lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
        result_ref=CASE WHEN %s THEN %s ELSE result_ref END WHERE kind=%s AND task_id=%s
        AND (progress,last_error,state) IS DISTINCT FROM (%s,%s,coalesce(%s,state))""",
        (
            Jsonb(progress),
            record.get("error", ""),
            terminal == "cancelled",
            terminal,
            bool(terminal),
            bool(terminal),
            bool(terminal),
            terminal == "succeeded",
            Jsonb({"search_id": search}),
            KIND,
            identity,
            Jsonb(progress),
            record.get("error", ""),
            terminal,
        ),
    )
