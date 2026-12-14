"""Saved search results and the projection of their current task generation."""

from management_common.clock import utc_now

from psycopg.types.json import Jsonb
from management_common.tasks.schema import task_table as table
from management_common.database.time import instant, epoch_seconds
from management_common.tasks import store as tasks
from management_common.tasks.attempts import current_attempt
from .semantic_search_runs import SearchRunSuperseded
from .semantic_search_runtime import CONTRACT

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
}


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
    record = {k: row[k] for k in (*TEXT, "search_id") if row[k] is not None}
    record.update({k: row[k + "_json"] for k in JSON if row[k + "_json"] is not None})
    record.update(row["task_progress"])
    state = row["state"]
    record["status"] = (
        {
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


def _lock_task(connection, identity, *, require_active, run=None):
    # All writers lock the business row before the task. A stop or lost
    # lease must also fence a replay that will not change visible progress.
    authority = "" if run is None else """,
        coalesce(nullif(payload->>'creator',''),actor) AS creator,
        (payload->>'run_generation')::bigint AS generation"""
    existing = connection.execute(
        f"""SELECT state, progress, last_error, cancel_requested_at, lease_owner, attempts,
                   lease_until>clock_timestamp() AS leased {authority}
            FROM {table()} WHERE kind=%s AND task_id=%s FOR UPDATE""",
        (KIND, identity),
    ).fetchone()
    if require_active and (not existing or existing["state"] not in ("queued", "running")
                           or existing["cancel_requested_at"] is not None):
        raise SearchRunSuperseded("search task stopped before publication")
    if run is not None and (existing["creator"] != run.created_by or existing["generation"] != run.run_generation):
        raise SearchRunSuperseded("semantic search run is no longer current")
    attempt = current_attempt()
    if attempt and attempt["kind"] == KIND and (
        not existing or attempt["task_id"] != identity or not existing["leased"]
        or existing["cancel_requested_at"] is not None
        or (attempt["lease_owner"], attempt["attempts"]) != (existing["lease_owner"], existing["attempts"])
    ):
        raise SearchRunSuperseded("search task lease expired")
    return existing, attempt


def progress(connection, run, fields, *, message_id):
    """Report a phase without loading, serializing or rewriting the ranking."""
    identity = task_id(run.search_id, run.run_generation)
    head = connection.execute(
        """SELECT message_id FROM jobs WHERE search_id=%s AND surface=%s
           AND current_task_id=%s AND execution_contract=%s FOR UPDATE""",
        (run.search_id, run.surface, identity, CONTRACT),
    ).fetchone()
    if not head:
        raise SearchRunSuperseded("semantic search run is no longer current")
    task, attempt = _lock_task(connection, identity, require_active=True, run=run)
    previous = task["progress"]
    if "completed_batch_count" in previous:
        # Recovery walks the frozen plan from the beginning. Keep the visible
        # position until the caller reaches a later phase of this same run.
        index = fields.get("completed_batch_count", -1)
        if index < previous["completed_batch_count"] or (
            index == previous["completed_batch_count"] and previous.get("observation_pending")
            and head["message_id"] == message_id and not fields["observation_pending"]
        ):
            return False
    updated = {**previous, **fields}
    assigned = message_id is not None and message_id != head["message_id"]
    if not assigned and updated == previous and not task["last_error"]:
        return False
    guard = tasks.Match(attempt=attempt if attempt and attempt["kind"] == KIND else None,
                        states=("queued", "running"), uncancelled=True)
    if not tasks.record(connection, KIND, identity, match=guard, values={"progress": updated, "last_error": ""}):
        raise SearchRunSuperseded("search task lease expired")
    if assigned:
        connection.execute("UPDATE jobs SET message_id=%s WHERE search_id=%s", (message_id, run.search_id))
    return True


def save(connection, record, *, require_active=False):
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
    }
    if unknown := record.keys() - fields:
        raise ValueError("Unknown search fields: " + ", ".join(sorted(unknown)))
    search = record["search_id"]
    from management_common.state import deletions
    if deletions.get(connection, "search", search):
        raise SearchRunSuperseded("Search has been deleted")
    generation = int(record.get("run_generation") or 0)
    identity = task_id(search, generation)
    existing, attempt = _lock_task(connection, identity, require_active=require_active)
    if not existing:
        created = instant(record.get("created_at")) or utc_now()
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
    row.update(current_task_id=identity)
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
    if attempt and not terminal and not record.get("error"):
        tasks.update_progress(
            connection,
            attempt,
            progress,
            force=progress.get("step") != existing["progress"].get("step"),
        )
        return
    error = record.get("error", "")
    if existing and existing["progress"] == progress and existing["last_error"] == error and terminal in (None, existing["state"]):
        return
    values = {"progress": progress, "last_error": error}
    if terminal == "succeeded":
        values["result_ref"] = {"search_id": search}
    tasks.record(connection, KIND, identity, values=values, terminal=terminal,
                 cancelled_at=tasks.NOW if terminal == "cancelled" else None)
