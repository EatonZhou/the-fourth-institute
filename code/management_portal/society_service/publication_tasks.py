"""Society-owned publication tasks admitted with their source transaction."""
from management_common.tasks import runtime as task_runtime

import logging
import threading
from uuid import uuid4

from management_common.tasks.schema import task_table as table
from management_common.tasks import store
from management_common.tasks.attempts import TaskFailure, TaskRetry, attempt_scope

PROJECTION = "society.resident_projection"
DELIVERY = "society.resident_delivery"
RELEASE = "society.resident_execution_release"
ACTIVE = store.ACTIVE


def after_commit(callback):
    from . import invariant_locks
    from .state_store import get_lineage_data_store

    get_lineage_data_store().database.after_commit(lambda: invariant_locks.defer_until_state_unlock(callback))


def advance_after_commit(kind, task_id):
    after_commit(lambda: task_runtime.advance(kind, task_id))


def run_inline(kind, task_id, handler):
    """Foreground confirmation uses the same claim, renewal and completion fences as the scanner."""
    db = store.database()
    with db.transaction() as c:
        job = store.claim_one(c, uuid4().hex, kind, task_id, owner_service="SocietyService", lease_seconds=90)
    if not job:
        return False
    if job.get("cancel_requested_at"):
        db.write(lambda c: store.finish(c, job))
        return True
    done = threading.Event()

    def renew():
        while not done.wait(30):
            db.write(lambda c: store.renew(c, [job], 90))

    worker = threading.Thread(target=renew, name="society-publication-lease", daemon=True)
    worker.start()
    try:
        with attempt_scope(job):
            delay = handler(task_id, job["payload"])
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        logging.getLogger(__name__).exception("Society task %s failed: %s", task_id, reason)
        db.write(lambda c: store.finish(c, job, delay=2, error=reason))
        raise
    else:
        if isinstance(delay, TaskFailure):
            db.write(lambda c: store.finish(c, job, state="failed", error=delay.reason))
        elif isinstance(delay, TaskRetry):
            db.write(lambda c: store.finish(c, job, delay=delay.delay, error=delay.reason))
        else:
            db.write(lambda c: store.finish(c, job, delay=delay))
    finally:
        done.set()
        worker.join()
    return True


def stage(connection, kind, task_id, payload, subject, actor="", *, immediate=False):
    if kind in {"society.resident_terminal", "society.followup"}:
        # Completed publications with discarded inputs retain their stable delivery ID.
        # Publications with facts still go through enqueue's full conflict check.
        if connection.execute(
            f"SELECT 1 FROM {table()} WHERE kind=%s AND task_id=%s "
            "AND ended_at IS NOT NULL AND payload=jsonb_build_object('publication_id',task_id)",
            (kind, task_id),
        ).fetchone():
            return False
    inserted = store.enqueue(
        connection, kind=kind, task_id=task_id, payload=payload, subject=subject, actor=actor
    )
    if inserted and immediate:
        advance_after_commit(kind, task_id)
    return inserted


def expired(task_id, payload, reason):
    """The owner scanner records the terminal error on this task."""


def register():
    from .resident import delivery_work, released_executions, resource_projection

    for kind, handler in (
        (DELIVERY, delivery_work.run),
        (RELEASE, released_executions.run),
        (PROJECTION, resource_projection.run),
    ):
        task_runtime.register(kind, handler, expired)
