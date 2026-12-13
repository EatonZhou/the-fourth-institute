"""Admit collaboration publications in the graph writer's transaction."""
from management_common.tasks import store

KIND = "society.collaboration_projection"


def enqueue(connection, resource_id, *, task_id=None):
    if not task_id:
        row = connection.execute("SELECT pg_current_xact_id()::text AS id").fetchone()
        xid = row[0] if isinstance(row, tuple) else row["id"]
        task_id = f"collaboration:{resource_id}:{xid}"
    store.enqueue(connection, kind=KIND, task_id=task_id, subject=resource_id,
                  payload={"resource_id": resource_id, "stream": "collaboration:" + resource_id})
