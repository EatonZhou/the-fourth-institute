"""Handlers for leased Workbench jobs. Only business identifiers enter the queue."""
from management_common.tasks import runtime as task_runtime

from management_portal.resources.projection_releases import (
    TASK_KIND as RELEASE, attach_missing_tasks as migrate, consume, expire_release,
)

from .generation_storage import GENERATION, enqueue_generation as enqueue_generation

ACTIVE = ("submitting", "running")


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
    from .resource_lifecycle import release_resource
    result = consume(payload["resource_id"], release_resource, task_id=task_id)
    if result and result["status"] == "retry":
        raise RuntimeError(result["error"])


def register():
    task_runtime.register(GENERATION, run_generation, expire_generation)
    task_runtime.register(RELEASE, run_release, expire_release)
