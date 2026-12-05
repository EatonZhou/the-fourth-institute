"""One task for the complete, frozen batch plan of one search generation."""

from psycopg.types.json import Jsonb

from management_common.canonical_json import canonical_json_digest
from management_common.portal.database import _database_schema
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
    table = f'"{_database_schema("business_tasks")}".tasks'
    live = connection.execute(
        f"""SELECT 1 FROM {table} WHERE kind=%s AND task_id=%s
                      AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp() FOR UPDATE""",
        (attempt["kind"], attempt["task_id"], attempt["lease_owner"], attempt["attempts"]),
    ).fetchone()
    if not live:
        raise RuntimeError("Service invocation task lease expired")


def admit(connection, key):
    enqueue(
        connection, kind=KIND, task_id=identifier(key), subject=key[2], actor=key[0], payload=payload(key)
    )


def update(connection, key, status, cancel=False, *, reason="", fenced=False):
    table = f'"{_database_schema("business_tasks")}".tasks'
    state = OUTCOME.get(status)
    progress = {"step": status}
    result = {"search_id": key[2], "generation": key[3], "surface": key[1]}
    connection.execute(
        f"""UPDATE {table} SET progress=%s, updated_at=now(),
            result_ref=%s, last_error=%s,
            state=COALESCE(%s,state), ended_at=CASE WHEN %s THEN now() ELSE ended_at END,
            lease_owner=CASE WHEN %s THEN NULL ELSE lease_owner END,
            lease_until=CASE WHEN %s THEN NULL ELSE lease_until END,
            cancel_requested_at=CASE WHEN %s THEN COALESCE(cancel_requested_at,now()) ELSE cancel_requested_at END
            WHERE kind=%s AND task_id=%s AND (ended_at IS NULL OR %s)
              AND (progress IS DISTINCT FROM %s OR (%s AND cancel_requested_at IS NULL))""",
        (
            Jsonb(progress),
            Jsonb(result),
            reason or ("Service invocation failed" if state == "failed" else ""),
            state,
            bool(state),
            bool(state),
            bool(state),
            cancel,
            KIND,
            identifier(key),
            fenced,
            Jsonb(progress),
            cancel,
        ),
    )


def read(connection, key):
    row = read_task(connection, KIND, identifier(key))
    if row is None:
        raise RuntimeError("Missing service invocation task")
    return row["progress"]["step"], row["cancel_requested_at"] is not None


def advance(task_id, facts):
    from .service_invocation_domain import get_invocation

    receipt = get_invocation(job=facts, surface=facts["surface"])["receipt"]
    return None if receipt["status"] in OUTCOME else 30


def expire(task_id, facts, reason):
    from .service_invocation_domain import _store

    store = _store()
    store.fail(facts, facts["surface"], reason=reason)
    # The same transaction admitted a fenced cancellation task for any active
    # inputs. The caller may die after the fence and before contacting a Resident.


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


def cancel_invocation(task_id, facts):
    from .service_invocation_domain import cancel_invocation as cancel

    cancel(job=facts, surface=facts["surface"])


def cancel_inputs(task_id, facts):
    from .service_invocation_domain import _cancel_pending, _store

    _cancel_pending(facts, facts["surface"])
    pending = _store().cancellation_targets(facts, facts["surface"])
    return 30 if any(batch["run_generation"] == facts["run_generation"] for batch in pending) else None


def expire_cancellation(task_id, facts, reason):
    if cancel_inputs(task_id, facts):
        raise RuntimeError("Resident input cancellation still unacknowledged")


def register_handlers():
    from management_portal.resources.business_tasks import register

    register(KIND, advance, expire, on_cancel=cancel_invocation)
    register(CANCEL, cancel_inputs, expire_cancellation)


def cleanup_search(objects, cause):
    """Fence every frozen search generation and schedule pending child cancellations."""
    from .service_invocation_store import get_store
    for obj in objects:
        job = {**obj, "search_id":obj["resource_id"]}
        get_store().cancel(job, obj["surface"], deleted=True)
