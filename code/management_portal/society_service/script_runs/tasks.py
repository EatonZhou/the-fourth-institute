"""Task projections for native script execution, completion delivery and retention."""

from management_common.tasks import store as task_store

from datetime import datetime, timedelta, timezone

from management_common.database.time import instant
from management_common.portal.database import _database_schema
from management_common.tasks.store import current_attempt, enqueue

RUN = "script.run"
DELIVERY = "script.finished"
RETENTION = "script.retention"
ARTIFACT_DAYS = 7
RECORD_DAYS = 60
TERMINAL = {"succeeded", "cancelled", "lost", "timed_out", "failed"}


def table():
    return f'"{_database_schema("business_tasks")}".tasks'


def require_current_attempt(connection, identifier):
    attempt = current_attempt()
    if not attempt or attempt["kind"] not in (RUN, DELIVERY, RETENTION) or attempt["task_id"] != identifier:
        return
    live = connection.execute(
        f"""SELECT 1 FROM {table()} WHERE kind=%s AND task_id=%s
                     AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp() FOR UPDATE""",
        (attempt["kind"], identifier, attempt["lease_owner"], attempt["attempts"]),
    ).fetchone()
    if not live:
        raise RuntimeError("Native script task lease expired")


def runs():
    return f"""(SELECT r.*, coalesce(t.progress->>'step','running') AS status,
            t.created_at AS started_at, t.ended_at AS finished_at,
            (t.cancel_requested_at IS NOT NULL) AS cancel_requested,
            coalesce(d.state='succeeded',false) AS notified
            FROM runs r JOIN {table()} t ON t.kind='{RUN}' AND t.task_id=r.script_run_id
            LEFT JOIN {table()} d ON d.kind='{DELIVERY}' AND d.task_id=r.script_run_id)"""


def observation_deadline(started, timeout):
    if timeout is None:
        return started + timedelta(days=1)
    try:
        return started + timedelta(seconds=timeout + 90)
    except OverflowError:
        return datetime.max.replace(tzinfo=timezone.utc)


def accept(connection, record):
    started = instant(record.get("started_at")) or datetime.now(timezone.utc)
    timeout = record.get("timeout_seconds")
    # Untimed native runs renew their observation horizon on positive liveness.
    deadline = observation_deadline(started, timeout)
    identifier = record["script_run_id"]
    accepted = enqueue(
        connection,
        kind=RUN,
        task_id=identifier,
        payload={},
        subject=record.get("lineage_id") or identifier,
        actor=record.get("caller_id") or "",
        deadline_at=deadline,
    )
    if not accepted:
        raise ValueError("Script run identity already has a permanent task")
    task_store.record(connection, RUN, identifier, values={"created_at": started, "progress": {"step": "running"},
                      "result_ref": {"script_run_id": identifier}},
                      cancelled_at=started if record.get("cancel_requested") else None, touch=False)


def record_outcome(connection, record):
    identifier = record["script_run_id"]
    step = record["status"]
    finished = instant(record.get("finished_at")) or datetime.now(timezone.utc)
    subject = record.get("lineage_id") or identifier
    actor = record.get("caller_id") or ""
    state = step if step in {"succeeded", "cancelled"} else "failed"
    # A terminal transition may change only the permanent task row.
    connection.execute("SELECT pg_notify('tfi_changes', %s)",
                       (_database_schema("script_runs") + ":home_scheduled:" + subject,))
    reason = record.get("error_code") or (f"Script {step}" if state == "failed" else "")
    task_store.record(connection, RUN, identifier, terminal=state, states=task_store.OPEN_STATES,
                      values={"progress": {"step": step}, "ended_at": finished, "last_error": reason})
    enqueue(
        connection,
        kind=DELIVERY,
        task_id=identifier,
        payload={},
        subject=subject,
        actor=actor,
        deadline_at=finished + timedelta(days=7),
    )
    enqueue(
        connection,
        kind=RETENTION,
        task_id=identifier,
        payload={},
        subject=subject,
        actor=actor,
        deadline_at=finished + timedelta(days=RECORD_DAYS + 7),
    )
    task_store.record(connection, RETENTION, identifier, attempts=0, touch=False,
                      values={"next_attempt_at": finished + timedelta(days=ARTIFACT_DAYS)})
    if record.get("notified"):
        delivered(connection, identifier, finished)


def delivered(connection, identifier, finished=None):
    task_store.record(connection, DELIVERY, identifier, terminal="succeeded", states=task_store.OPEN_STATES,
                      values={"ended_at": finished or task_store.NOW, "last_error": ""})
