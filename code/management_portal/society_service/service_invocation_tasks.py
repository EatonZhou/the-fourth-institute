"""One task for the complete, frozen batch plan of one search generation."""

from management_common.tasks import store as task_store


from management_common.canonical_json import canonical_json_digest
from management_common.tasks.store import current_attempt, enqueue, read_task

KIND = "society.service_invocation"
CANCEL = "society.service_invocation_cancel"
OUTCOME = {
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "deleted": "cancelled",
    "superseded": "cancelled",
}


def identifier(key):
    return canonical_json_digest(list(key), allow_nan=False)


def payload(key):
    return dict(zip(("created_by", "surface", "search_id", "run_generation"), key, strict=True))


def require_current_attempt(connection, key):
    attempt = current_attempt()
    if not attempt or attempt["kind"] not in (KIND, CANCEL) or attempt["task_id"] != identifier(key):
        return
    if not task_store.lock_attempt(connection, attempt):
        raise RuntimeError("Service invocation task lease expired")


def admit(connection, key):
    enqueue(
        connection, kind=KIND, task_id=identifier(key), subject=key[2], actor=key[0], payload=payload(key)
    )


def update(connection, key, status, cancel=False, *, reason="", fenced=False):
    task_id = identifier(key)
    state = OUTCOME.get(status)
    progress = {"step": status}
    result = {"search_id": key[2], "generation": key[3], "surface": key[1]}
    row = connection.execute(f"""SELECT progress, cancel_requested_at, ended_at FROM {task_store.task_table()}
        WHERE kind=%s AND task_id=%s FOR UPDATE""", (KIND, task_id)).fetchone()
    if not row or (row["ended_at"] is not None and not fenced):
        return
    if row["progress"] == progress and not (cancel and row["cancel_requested_at"] is None):
        return
    values = {"progress": progress, "result_ref": result,
              "last_error": reason or ("Service invocation failed" if state == "failed" else "")}
    if state:
        values["ended_at"] = task_store.NOW
    task_store.record(connection, KIND, task_id, terminal=state, values=values,
                      cancelled_at=task_store.NOW if cancel else None)


def read(connection, key):
    row = read_task(connection, KIND, identifier(key))
    if row is None:
        raise RuntimeError("Missing service invocation task")
    return row["progress"]["step"], row["cancel_requested_at"] is not None


def enqueue_cancellations(connection, key, record):
    if any(
        batch["status"] not in {"prepared", "completed", "failed", "cancelled"}
        and not batch.get("cancel_delivered")
        for batch in record["batches"]
    ):
        enqueue(
            connection,
            kind=CANCEL,
            task_id=identifier(key),
            subject=key[2],
            actor=key[0],
            payload=payload(key),
        )
