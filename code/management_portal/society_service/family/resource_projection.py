"""Publish current Family and Lineage resources through Society's task scanner."""
from management_common.state import deletions
from .projection_tasks import KIND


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
    from management_common.tasks.runtime import register

    register(KIND, publish, lambda task_id, payload, reason: publish(task_id, payload))
