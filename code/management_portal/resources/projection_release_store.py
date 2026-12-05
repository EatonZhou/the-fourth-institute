"""Resource-owned durable projection release outbox, consumed by Workbench.

Original actor, retry state and extensions survive migration and recovery.
"""

from datetime import timedelta

from management_common.clock import utc_now
from uuid import uuid4

from management_common.tasks import store as task_store

from .registry_import import RegistrationRecords

TASK_KIND = "workbench.projection_release"
TABLE = 'projection_release_records'
KINDS = ('resource_projection_releases',)


def enqueue_release(connection, document):
    task_id = uuid4().hex
    task_store.enqueue(connection, kind=TASK_KIND, task_id=task_id,
                           subject=document["resource_id"], actor=document.get("actor") or "",
                           payload={"resource_id": document["resource_id"]},
                           deadline_at=utc_now() + timedelta(days=7))
    return {**document, "task_id": task_id}


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Projection release record must be an object")


def pending(database):
    # Enqueue and failed attempts both receive a new registry revision. Taking
    # the oldest revision first gives retries a turn even under continuous load.
    with database.read_current() as connection:
        rows = connection.execute(
            f"SELECT document_json FROM {TABLE} ORDER BY revision, document_id"
        ).fetchall()
    return [row["document_json"] for row in rows]


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "", frozenset(), "Restored projection release facts disagree",
)
initialize = _records.initialize
import_restored = _records.restore
