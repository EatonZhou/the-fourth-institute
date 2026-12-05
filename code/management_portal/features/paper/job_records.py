"""Paper's SQL projection of shared task rows and domain results."""
from management_common.tasks.kinds import declaration

from management_common.tasks.schema import task_table as tasks
from management_common.tasks import store as task_store
from management_common.state import deletions

from contextlib import contextmanager
from uuid import uuid4
from datetime import timedelta

from management_common.tasks.attempts import attempt_scope
from management_common.tasks.store import current_attempt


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
}


def relation(table):
    if table not in KINDS:
        return table
    source = tasks()
    extra = ""
    if table == "review_jobs":
        columns = """t.task_id AS job_id, t.subject AS paper_id, t.payload->>'paper_title' AS paper_title,
            t.payload->>'title' AS title, t.result_ref->>'review_id' AS review_id,
            t.payload->'handoff' AS process_owner"""
        extra = (f" AND NOT EXISTS (SELECT 1 FROM {deletions.table()} d "
                 "WHERE d.kind='paper-review-job' AND d.resource_id=t.task_id)")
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
    values = {}
    merge = {}
    if kind == "review" and "process_owner" in patch:
        merge["payload"] = {"handoff": patch["process_owner"]}
    if progress:
        merge["progress"] = progress
    if result:
        merge["result_ref"] = result
    for key, column in (("error", "last_error"), ("created_at", "created_at"), ("created_by", "actor")):
        if key in patch:
            values[column] = instant(patch[key]) if key == "created_at" else patch[key]
    if patch.get("updated_at"):
        values["updated_at"] = instant(patch["updated_at"])
    if values or merge or new_state or "updated_at" in patch:
        task_store.record(connection, "paper-" + kind, identity, values=values, merge=merge,
                          terminal=new_state, finished_at=values.get("updated_at"))


def lock_attempt(connection, attempt):
    if not task_store.lock_attempt(connection, attempt):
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
        owner_service=declaration(kind).owner_service,
        lease_seconds=lease_seconds,
        expired=expired,
    )


def release(connection, attempt, delay=0):
    task_store.record(connection, attempt["kind"], attempt["task_id"],
                      match=task_store.Match(attempt=attempt, states=("running",)),
                      requeue=True, values={"next_attempt_at": timedelta(seconds=delay)})
