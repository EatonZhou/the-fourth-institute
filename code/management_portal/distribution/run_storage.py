"""Release run state and lease-fenced stage writes within the caller transaction."""
from management_common.tasks.schema import task_table as tasks
from management_common.tasks import store as task_store

from management_common.tasks.store import current_attempt

KIND = "distribution.run"
TERMINALS = {"succeeded", "failed", "cancelled", "needs_configuration"}


def runs():
    return f"""(SELECT r.*, CASE WHEN t.state='cancelled' THEN 'cancelled' ELSE t.progress->>'step' END AS state, t.created_at, t.updated_at
                FROM runs r JOIN {tasks()} t ON t.kind='distribution.run' AND t.task_id=r.task_id)"""


def write_stage(connection, task_id, step, *, run_id, reason=""):
    attempt = current_attempt()
    if attempt and (attempt["kind"], attempt["task_id"]) != (KIND, task_id):
        attempt = None
    terminal = step in TERMINALS
    state = step if step in {"succeeded", "cancelled"} else "failed"
    values = {"progress": {"step": step}, "last_error": reason, "result_ref": {"run_id": run_id}}
    if terminal:
        values["ended_at"] = task_store.NOW
    updated = task_store.record(connection, KIND, task_id, match=task_store.Match(attempt=attempt),
                                terminal=state if terminal else None, values=values)
    if attempt and not updated:
        raise RuntimeError("Distribution task lease expired")


def needs_dispatch(connection, task_id):
    return connection.execute(
        f"""SELECT 1 FROM {tasks()} WHERE kind=%s AND task_id=%s
                                  AND ended_at IS NULL AND NOT (progress ? 'dispatched')""",
        (KIND, task_id),
    ).fetchone() is not None


def mark_dispatched(connection, task_id):
    task_store.record(connection, KIND, task_id, match=task_store.Match(states=task_store.OPEN_STATES),
                      merge={"progress": {"dispatched": True}}, touch=False)
