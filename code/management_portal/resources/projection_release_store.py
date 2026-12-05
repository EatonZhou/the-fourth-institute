"""Resource-owned durable projection release outbox, consumed by Workbench.

Original actor, retry state and extensions survive migration and recovery.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from management_common.tasks import business_tasks

TASK_KIND = "workbench.projection_release"
TABLE = 'projection_release_records'
KINDS = ('resource_projection_releases',)


def enqueue_release(connection, document):
    task_id = uuid4().hex
    business_tasks.enqueue(connection, kind=TASK_KIND, task_id=task_id,
                           subject=document["resource_id"], actor=document.get("actor") or "",
                           payload={"resource_id": document["resource_id"]},
                           deadline_at=datetime.now(timezone.utc) + timedelta(days=7))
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


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('resource_projection_releases')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS projection_release_records_revision_idx ON {s}.{TABLE}(revision)"
    )


def import_restored(connection, schema):
    """Offline target install; exact duplicate copies only, never live repair."""
    from .registry_import import import_registrations

    initialize(connection, schema)
    return import_registrations(
        connection,
        schema,
        TABLE,
        KINDS,
        "Restored projection release facts disagree",
    )
