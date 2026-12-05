"""Publish current Family and Lineage resources through Society's task scanner."""
from management_common.state import deletions
from management_common.tasks import store

KIND = "society.collaboration_projection"


def enqueue(connection, resource_id, *, task_id=None):
    if not task_id:
        row = connection.execute("SELECT pg_current_xact_id()::text AS id").fetchone()
        xid = row[0] if isinstance(row, tuple) else row["id"]
        task_id = f"collaboration:{resource_id}:{xid}"
    store.enqueue(connection, kind=KIND, task_id=task_id, subject=resource_id,
                  payload={"resource_id": resource_id, "stream": "collaboration:" + resource_id})


def publish(task_id, payload):
    from .. import resource_client
    from ..lineage import state
    from ..state_store import get_lineage_data_store

    resource_id = payload["resource_id"]
    kind = "family" if resource_id.startswith("family_") else "lineage"
    with get_lineage_data_store().database.read() as conn:
        if deletions.get(conn, kind, resource_id):
            return  # The committed deletion already owns removing this descriptor.
    if kind == "family":
        resource_client.sync_families([resource_id])
    else:
        state._publish_lineage_resource_projection(resource_id, None)


def register_handlers():
    from management_portal.resources.business_tasks import register

    register(KIND, publish, lambda task_id, payload, reason: publish(task_id, payload))
