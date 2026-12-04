"""Recover the Web admission and observe stage reports from the release Family."""

from management_common.portal.database import _database_schema
from management_common.tasks.store import current_attempt

KIND = "distribution.run"
TERMINALS = {"succeeded", "failed", "cancelled", "needs_configuration"}


def tasks():
    return f'"{_database_schema("business_tasks")}".tasks'


def runs():
    return f"""(SELECT r.*, CASE WHEN t.state='cancelled' THEN 'cancelled' ELSE t.progress->>'step' END AS state, t.created_at, t.updated_at
                FROM runs r JOIN {tasks()} t ON t.kind='distribution.run' AND t.task_id=r.task_id)"""


def write_stage(connection, task_id, step, *, reason=""):
    attempt = current_attempt()
    if attempt and attempt["kind"] == KIND and attempt["task_id"] == task_id:
        held = connection.execute(
            f"""SELECT 1 FROM {tasks()} WHERE kind=%s AND task_id=%s
                     AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp() FOR UPDATE""",
            (KIND, task_id, attempt["lease_owner"], attempt["attempts"]),
        ).fetchone()
        if not held:
            raise RuntimeError("Distribution task lease expired")
    terminal = step in TERMINALS
    state = step if step in {"succeeded", "cancelled"} else "failed"
    connection.execute(
        f"""UPDATE {tasks()} SET progress=jsonb_build_object('step',%s::text),
          updated_at=now(), last_error=%s,
          state=CASE WHEN %s THEN %s ELSE state END,
          ended_at=CASE WHEN %s THEN now() ELSE ended_at END,
          lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
          lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
          result_ref=jsonb_build_object('run_id',payload->>'run_id')
          WHERE kind=%s AND task_id=%s""",
        (step, reason, terminal, state, terminal, terminal, terminal, KIND, task_id),
    )


def dispatch_pending(run):
    from .service import dispatch_run
    from .store import database

    with database().read() as connection:
        receipt = connection.execute(
            f"""SELECT 1 FROM {tasks()} WHERE kind=%s AND task_id=%s
                                      AND ended_at IS NULL AND NOT (progress ? 'dispatched')""",
            (KIND, run["task_id"]),
        ).fetchone()
    if not receipt:
        return
    dispatch_run(run)
    # A lost acknowledgement reuses the Family message identity derived from run_id.
    with database().transaction() as connection:
        connection.execute(
            f"""UPDATE {tasks()} SET progress=progress || '{{"dispatched":true}}'::jsonb
                              WHERE kind=%s AND task_id=%s AND ended_at IS NULL""",
            (KIND, run["task_id"]),
        )


def advance(identifier, payload):
    from .store import ReleaseStore

    run = ReleaseStore().get_run(payload["run_id"])
    if run["task_id"] != identifier or run["state"] in TERMINALS:
        return None
    if run["state"] in {"awaiting_supervisor", "resolving"} and run["revision"] == 1:
        dispatch_pending(run)
    return 60


def expire(identifier, payload, reason):
    from .store import ReleaseStore

    store = ReleaseStore()
    run = store.get_run(payload["run_id"])
    if run["task_id"] == identifier and run["state"] not in TERMINALS:
        store.report(
            run["run_id"],
            state="failed",
            stage="deadline",
            expected_revision=run["revision"],
            evidence={"reason": reason, "previous_stage": run["state"]},
        )


def register_handlers():
    from management_portal.resources.business_tasks import register

    register(KIND, advance, expire)
