"""Paper's SQL projection of shared task rows and domain results."""

from contextlib import contextmanager
from uuid import uuid4

from management_common.tasks.attempts import attempt_scope
from management_common.tasks.store import current_attempt

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.database.time import instant

KINDS = {
    "deep_read_jobs": "deep-read",
    "exp_jobs": "exp",
    "review_jobs": "review",
    "collector_jobs": "collection",
}
LIFECYCLE = {
    "step",
    "status",
    "progress",
    "created_by",
    "created_at",
    "updated_at",
    "error",
    "process_owner",
}
TERMINAL = {
    "done": "succeeded",
    "skipped": "succeeded",
    "error": "failed",
    "failed": "failed",
    "interrupted": "failed",
    "cancelled": "cancelled",
    "deleted": "cancelled",
}


def tasks():
    return f'"{_database_schema("business_tasks")}".tasks'


def relation(table):
    if table not in KINDS:
        return table
    source = tasks()
    extra = ""
    if table == "review_jobs":
        columns = """t.task_id AS job_id, t.subject AS paper_id, t.payload->>'paper_title' AS paper_title,
            t.payload->>'title' AS title, t.result_ref->>'review_id' AS review_id,
            t.payload->'handoff' AS process_owner"""
        extra = " AND COALESCE(t.result_ref->>'removed','false') <> 'true'"
    else:
        columns = "r.*"
        if table == "collector_jobs":
            columns += ", t.result_ref->'collector_process_owner' AS process_owner"
        source += f" t JOIN {table} r ON r.job_id=t.task_id"
    if table == "review_jobs":
        source += " t"
    return f"""(SELECT {columns}, t.actor AS created_by, t.created_at,t.updated_at,
        t.progress->>'step' AS step, (t.progress->>'percent')::int AS progress,
        t.last_error AS error, CASE t.state WHEN 'succeeded' THEN 'done' WHEN 'failed' THEN 'error'
            WHEN 'expiring' THEN 'running' ELSE t.state END AS status
        FROM {source} WHERE t.kind='paper-{KINDS[table]}'{extra}) paper_job"""


def admit(connection, table, record):
    from .task_queue import enqueue

    kind = KINDS[table]
    payload = {}
    if table == "collector_jobs" and record.get("created_by"):
        payload["actor"] = record["created_by"]
    elif table == "review_jobs":
        payload = {k: record[k] for k in ("paper_title", "title") if k in record}
    return enqueue(
        kind,
        record["job_id"],
        payload,
        connection=connection,
        subject=record.get("paper_id", ""),
        actor=record.get("created_by", ""),
    )


def change(connection, kind, identity, patch):
    """Write the lifecycle fields in the same transaction as the business result."""
    progress = {
        dest: patch[src]
        for src, dest in (("step", "step"), ("progress", "percent"))
        if src in patch
    }
    result = {
        k: patch[k]
        for k in ("review_id", "analysis_path", "exp_path", "result_path")
        if patch.get(k)
    }
    if kind == "collection" and "process_owner" in patch:
        result["collector_process_owner"] = patch["process_owner"]
    new_state = TERMINAL.get(patch.get("status"))
    fields = []
    args = []
    if new_state:
        fields += [
            "state=%s",
            "lease_owner=NULL",
            "lease_until=NULL",
            "ended_at=COALESCE(ended_at,%s,now())",
        ]
        args += [
            new_state,
            instant(patch["updated_at"]) if patch.get("updated_at") else None,
        ]
    if kind == "review" and "process_owner" in patch:
        fields.append("payload=payload || %s")
        args.append(Jsonb({"handoff": patch["process_owner"]}))
    if progress:
        fields.append("progress=progress || %s")
        args.append(Jsonb(progress))
    if result:
        fields.append("result_ref=result_ref || %s")
        args.append(Jsonb(result))
    for key, column in (
        ("error", "last_error"),
        ("created_at", "created_at"),
        ("created_by", "actor"),
    ):
        if key in patch:
            fields.append(column + "=%s")
            args.append(instant(patch[key]) if key == "created_at" else patch[key])
    if fields or "updated_at" in patch:
        fields.append("updated_at=COALESCE(%s,clock_timestamp())")
        args.append(instant(patch["updated_at"]) if patch.get("updated_at") else None)
        connection.execute(
            f"UPDATE {tasks()} SET {','.join(fields)} WHERE kind=%s AND task_id=%s",
            [*args, "paper-" + kind, identity],
        )


def lock_attempt(connection, attempt):
    row = connection.execute(
        f"""SELECT 1 FROM {tasks()} WHERE kind=%s AND task_id=%s
        AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp() FOR UPDATE""",
        (
            attempt["kind"],
            attempt["task_id"],
            attempt["lease_owner"],
            attempt["attempts"],
        ),
    ).fetchone()
    if not row:
        from .job_ownership import OwnershipLost

        raise OwnershipLost("Paper task lease expired or superseded")


@contextmanager
def effect_guard(attempt=None, *, database=None):
    """Keep the claimed row locked through a Paper effect; ordinary non-task calls pass through."""
    attempt = current_attempt() if attempt is None else attempt
    if attempt is None:
        yield
        return
    from . import state_store
    with (database or state_store.database()).transaction() as connection:
        lock_attempt(connection, attempt)
        yield


@contextmanager
def claimed(kind, identity, *, lease_seconds=90):
    """Reuse the scanner claim, or compete for this exact row for inline execution."""
    from . import state_store
    from .job_ownership import OwnershipLost
    attempt = current_attempt()
    if attempt is not None:
        if (attempt["kind"], attempt["task_id"]) != (kind, identity):
            raise OwnershipLost("Paper task identity changed")
        with effect_guard(attempt):
            pass
        yield attempt
        return
    if not identity:
        raise OwnershipLost("Paper task identity missing")
    with state_store.database().transaction() as db:
        attempt = claim_now(db, kind, identity, lease_seconds)
    if attempt is None:
        yield None
        return
    try:
        with attempt_scope(attempt):
            yield attempt
    finally:
        with state_store.database().transaction() as db:
            release(db, attempt)


def claim_now(connection, kind, identity, lease_seconds, *, expired=False):
    """Inline callers compete for the same row as the Web scanner."""
    from management_common.tasks.store import claim_one

    return claim_one(
        connection,
        uuid4().hex,
        kind,
        identity,
        owner_service="Web",
        lease_seconds=lease_seconds,
        expired=expired,
    )


def release(connection, attempt, delay=0):
    connection.execute(
        f"""UPDATE {tasks()} SET state='queued',lease_owner=NULL,lease_until=NULL,
        next_attempt_at=least(deadline_at,clock_timestamp()+%s*interval '1 second'),updated_at=clock_timestamp()
        WHERE kind=%s AND task_id=%s AND lease_owner=%s AND attempts=%s AND state='running' AND lease_until>clock_timestamp()""",
        (
            delay,
            attempt["kind"],
            attempt["task_id"],
            attempt["lease_owner"],
            attempt["attempts"],
        ),
    )
