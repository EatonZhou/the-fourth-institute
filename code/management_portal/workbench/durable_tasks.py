"""Handlers for leased Workbench jobs. Only business identifiers enter the queue."""
from management_common.tasks import runtime as task_runtime
from datetime import timedelta

from management_portal.resources.projection_release_store import TASK_KIND as RELEASE, enqueue_release

from .generation_storage import GENERATION
ACTIVE = ("submitting", "running")


def enqueue_generation(connection, job_id, created_at, subject, actor):
    from management_common.tasks.store import enqueue
    return enqueue(connection, kind=GENERATION, task_id=job_id, payload={}, subject=subject, actor=actor,
                           deadline_at=created_at + timedelta(days=1))


def run_generation(task_id, payload):
    from management_common.tasks.store import OPEN_STATES, read_task
    from .service import get_service
    service = get_service()
    with service.store.database.read() as connection:
        row = read_task(connection, GENERATION, task_id)
    if row and row["state"] in OPEN_STATES:
        result = service.advance_generation(task_id, row["actor"])
        if result["status"] in ACTIVE:
            return 10
    return None


def expire_generation(task_id, payload, reason):
    """The scanner records the deadline failure with its attempt fence."""
    return None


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
    task_runtime.register(GENERATION, run_generation, expire_generation)
    task_runtime.register(RELEASE, run_release, expire_release)


def migrate():
    """Idempotently attach deferred work to legacy business facts."""
    from .resource_lifecycle import ResourceProjectionCleanup
    added_releases = 0
    cleanup = ResourceProjectionCleanup()
    for document in cleanup.pending():
        rid = document["resource_id"]
        with cleanup.lock(rid), cleanup.store.writer(cleanup.collection) as writer:
            current = writer.get(cleanup.collection, rid)
            if current and not current.get("task_id"):
                writer.put(cleanup.collection, rid, enqueue_release(writer.connection, current))
                added_releases += 1
    return {"added_releases": added_releases}
