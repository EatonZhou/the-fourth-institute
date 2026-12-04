"""Handlers for leased Workbench jobs. Only business identifiers enter the queue."""
from datetime import datetime, timedelta, timezone

from management_portal.resources import business_tasks
from management_portal.resources.projection_release_store import TASK_KIND as RELEASE, enqueue_release

GENERATION = "workbench.generation"
ACTIVE = ("submitting", "running")


def enqueue_generation(connection, job_id, created_at):
    return business_tasks.enqueue(connection, kind=GENERATION, task_id=job_id, payload={},
                           deadline_at=created_at + timedelta(days=1))


def run_generation(task_id, payload):
    from .service import get_service
    service = get_service()
    with service.store.database.read() as connection:
        row = connection.execute("SELECT actor, status FROM generations WHERE id=%s", (task_id,)).fetchone()
    if row and row["status"] in ACTIVE:
        result = service.advance_generation(task_id, row["actor"])
        if result["status"] in ACTIVE:
            return 10
    return None


def expire_generation(task_id, payload, reason):
    from .service import get_service
    service = get_service()
    with service.store.database.transaction() as connection:
        connection.execute("UPDATE generations SET status='failed', error=%s WHERE id=%s AND status=ANY(%s)",
                           (reason, task_id, list(ACTIVE)))


def run_release(task_id, payload):
    from .resource_lifecycle import ResourceProjectionCleanup
    result = ResourceProjectionCleanup().run_pending(resource_ids=[payload["resource_id"]], task_id=task_id)
    if result and result[0]["status"] == "retry":
        raise RuntimeError(result[0]["error"])


def expire_release(task_id, payload, reason):
    from .resource_lifecycle import ResourceProjectionCleanup
    cleanup = ResourceProjectionCleanup()
    rid = payload["resource_id"]
    with cleanup.store.writer(cleanup.collection) as writer:
        row = writer.get(cleanup.collection, rid)
        if row and row.get("task_id") == task_id and row.get("status") != "failed":
            writer.put(cleanup.collection, rid, {**row, "status": "failed", "error": reason})


def register():
    business_tasks.register(GENERATION, run_generation, expire_generation)
    business_tasks.register(RELEASE, run_release, expire_release)


def migrate():
    """Idempotently attach deferred work to legacy business facts."""
    from .service import get_service
    from .resource_lifecycle import ResourceProjectionCleanup
    service = get_service()
    added_generations = added_releases = 0
    with service.store.database.transaction() as connection:
        cancelled = connection.execute("""UPDATE generations g SET status='cancelled', error='所属工作台已删除'
                              WHERE status=ANY(%s) AND workbench_id IS NOT NULL AND NOT EXISTS
                                (SELECT 1 FROM apps WHERE id=g.workbench_id)""", (list(ACTIVE),)).rowcount
        for row in connection.execute("SELECT id, created_at FROM generations WHERE status=ANY(%s)", (list(ACTIVE),)):
            created_at = row["created_at"] or datetime.fromtimestamp(0, timezone.utc)
            added_generations += int(enqueue_generation(connection, row["id"], created_at))
    cleanup = ResourceProjectionCleanup()
    for document in cleanup.pending():
        rid = document["resource_id"]
        with cleanup.lock(rid), cleanup.store.writer(cleanup.collection) as writer:
            current = writer.get(cleanup.collection, rid)
            if current and not current.get("task_id"):
                writer.put(cleanup.collection, rid, enqueue_release(writer.connection, current))
                added_releases += 1
    return {"cancelled_orphans": cancelled, "added_generations": added_generations, "added_releases": added_releases}
