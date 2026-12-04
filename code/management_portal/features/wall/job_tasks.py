"""Project the WALL action API from the shared task and its business record."""
from datetime import timedelta

from psycopg.types.json import Jsonb

from management_common.database.time import instant
from management_common.portal.database import _database_schema

KIND = "wall-job"
LIFETIME = timedelta(hours=24)
ACTIVE = frozenset({"queued", "routing", "preparing", "running"})
TERMINAL = {"completed": "succeeded", "blocked": "succeeded", "cancelled": "cancelled", "failed": "failed", "error": "failed"}
SUBMISSION = ("submission_state", "submission_reason", "submission_error")
FIELDS = {"actor", "status", "error", "created_at", "updated_at", "completed_at", "cancel_requested", *SUBMISSION}


def table():
    return f'"{_database_schema("business_tasks")}".tasks'


def project(row, task):
    progress = task["progress"]
    state = task["state"]
    if state == "succeeded":
        status = "blocked" if progress.get("outcome") == "blocked" else "completed"
    elif state == "failed" and progress.get("outcome") == "error":
        status = "error"
    elif state in ("failed", "cancelled"):
        status = state
    else:
        status = progress.get("step", "queued")
    values = {**row, "actor": task["actor"], "status": status, "created_at": task["created_at"],
              "updated_at": task["updated_at"], "completed_at": task["ended_at"],
              "error": progress.get("blocked_reason") if status == "blocked" else task["last_error"],
              "cancel_requested": task["cancel_requested_at"] is not None}
    values.update({k: progress[k] for k in SUBMISSION if k in progress})
    return values


def inputs(row):
    return {k: row[k] for k in ("project", "action", "block") if row.get(k) is not None}


def progress(job):
    status = job["status"]
    value = {k: job[k] for k in SUBMISSION if job.get(k) is not None}
    if status in ACTIVE:
        value["step"] = status
    elif status == "blocked":
        value.update(outcome=status, blocked_reason=job.get("error") or "")
    elif status == "error":
        value["outcome"] = status
    elif status not in TERMINAL:
        raise ValueError(f"Unknown WALL status {status!r}")
    return value


def lock_attempt(connection, job_id):
    from management_common.tasks.store import current_attempt

    attempt = current_attempt()
    if attempt is None:
        return
    if (attempt["kind"], attempt["task_id"]) != (KIND, job_id):
        raise RuntimeError("WALL task lease lost")
    row = connection.execute(f"""
        SELECT 1 FROM {table()} WHERE kind=%s AND task_id=%s
          AND lease_owner=%s AND attempts=%s AND state=%s AND lease_until>clock_timestamp()
          AND (state='expiring' OR deadline_at>clock_timestamp()) FOR UPDATE
        """, (KIND, job_id, attempt["lease_owner"], attempt["attempts"], attempt["state"])).fetchone()
    if not row:
        raise RuntimeError("WALL task lease lost")


def save(connection, job, previous):
    from management_common.tasks.store import enqueue

    created = instant(job.get("created_at") or 0)
    if previous is None:
        enqueue(connection, kind=KIND, task_id=job["id"], payload=inputs(job),
                deadline_at=created + LIFETIME, subject=job.get("project") or "", actor=job.get("actor") or "")
    terminal = TERMINAL.get(job["status"])
    updated = instant(job.get("updated_at")) or created
    changed = connection.execute(f"""
        UPDATE {table()} SET progress=%s, state=coalesce(%s,state),
            created_at=CASE WHEN %s THEN %s ELSE created_at END, updated_at=%s,
            cancel_requested_at=CASE WHEN %s THEN coalesce(cancel_requested_at,%s) ELSE cancel_requested_at END,
            ended_at=%s, last_error=%s,
            lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
            lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
            result_ref=%s
        WHERE kind=%s AND task_id=%s AND state IN ('queued','running','expiring')
        """, (Jsonb(progress(job)), terminal, previous is None, created, updated,
              bool(job.get("cancel_requested")), updated,
              (instant(job.get("completed_at")) or updated) if terminal else None,
              (job.get("error") or "") if job["status"] != "blocked" else "",
              bool(terminal), bool(terminal), Jsonb({"wall_job_id": job["id"]}),
              KIND, job["id"])).rowcount
    if not changed:
        raise RuntimeError("WALL task has already ended")


def enqueue_stop(connection, job):
    """A stop click can still owe cancellation after the original WALL task ends."""
    from management_common.tasks.store import enqueue, read_task
    from management_portal.society_service.workflow.lineage_workflows import HANDLE_FIELDS

    if not (job.get("request_id") or job.get("message_id")):
        return
    task_id = job["id"] + ":stop"
    if read_task(connection, KIND, task_id):
        return
    handle = {key: job[key] for key in (*HANDLE_FIELDS, "message_id") if job.get(key)}
    enqueue(connection, kind=KIND, task_id=task_id, subject=job.get("project") or "",
            actor=job.get("actor") or "", payload={"action": "stop", "job_id": job["id"],
                                                  "actor": job.get("actor") or "", "handle": handle})
