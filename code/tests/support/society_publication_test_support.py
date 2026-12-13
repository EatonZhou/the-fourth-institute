"""Drive one Society task attempt synchronously against the isolated test database."""

from uuid import uuid4

from management_common.tasks.attempts import attempt_scope

from management_portal.society_service import publication_tasks as tasks
from management_portal.society_service.resident import delivery_work, resource_projection
from management_portal.society_service.state_store import get_lineage_data_store


def active(kind, subject=None):
    db = get_lineage_data_store().database
    with db.read() as c:
        return tasks.store.list_tasks(c, kind=kind, subject=subject, unfinished=True)


def claim(c, kind, task_id):
    return tasks.store.claim_one(
        c, uuid4().hex, kind, task_id, owner_service="SocietyService", lease_seconds=60
    )


def attempt(kind, task_id, run, *, error=None, advance_clock=True):
    db = get_lineage_data_store().database
    with db.transaction() as c:
        if advance_clock:
            c.execute(
                f"UPDATE {tasks.table()} SET next_attempt_at=now() WHERE kind=%s AND task_id=%s "
                "AND state='queued' AND next_attempt_at>now()",
                (kind, task_id),
            )
        job = claim(c, kind, task_id)
    if not job:
        return
    if error:
        db.write(lambda c: tasks.store.finish(c, job, state="failed", error=error))
        return
    try:
        with attempt_scope(job):
            delay = run(task_id, job["payload"])
    except Exception as exc:
        reason = type(exc).__name__
        db.write(lambda c: tasks.store.finish(c, job, error=reason, delay=2))
        raise
    db.write(lambda c: tasks.store.finish(c, job, delay=delay))
    return delay


def terminal(task_id, error=None):
    from management_portal.society_service import terminal_handlers, terminal_outbox

    return attempt(terminal_outbox.KIND, task_id, terminal_handlers.run, error=error)


def followup(task_id, error=None):
    from management_portal.society_service import followup_handlers, followup_tasks

    return attempt(followup_tasks.KIND, task_id, followup_handlers.run, error=error)


def pending_ids():
    return sorted({row["subject"] for row in active(tasks.DELIVERY)})


def drain(resident_id):
    for row in reversed(active(tasks.DELIVERY, resident_id)):
        attempt(tasks.DELIVERY, row["task_id"], delivery_work.run)
    return resident_id not in pending_ids()


def recover():
    for rid in pending_ids():
        drain(rid)


def claim_projection(store, *, resident_id=""):
    with store.database.transaction() as c:
        rows = tasks.store.list_tasks(
            c, kind=tasks.PROJECTION, subject=resident_id.strip() or None, unfinished=True
        )
        return [job for row in reversed(rows) if (job := claim(c, tasks.PROJECTION, row["task_id"]))]


def complete_projection(store, claims):
    ready = []
    count = 0
    with store.database.transaction() as c:
        for job in claims:
            publisher = resource_projection.ResidentResourcePublisher(store, None)
            if publisher.acknowledge(job["task_id"], job["payload"], job):
                ready.append(job["subject"])
                count += 1
            else:
                count += tasks.store.finish(c, job)
    return {"completed": count, "ready_resident_ids": ready}


def publish_batch(publisher):
    count = 0
    for row in reversed(active(tasks.PROJECTION)):
        try:
            attempt(tasks.PROJECTION, row["task_id"], publisher.publish)
        except Exception:
            continue
        with publisher.store.database.read() as c:
            count += tasks.store.read_task(c, tasks.PROJECTION, row["task_id"])["state"] == "succeeded"
    return count
