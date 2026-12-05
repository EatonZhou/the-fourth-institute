"""Durable release of identities bound to a removed WALL card."""
from management_common.tasks.schema import ACTIVE
from management_common.tasks import store as task_store

from uuid import uuid4

from management_common.tasks import store as tasks
from .job_tasks import table

KIND = "wall.resident_cleanup"


def active(conn, project=None):
    predicate = " AND subject=%s" if project else ""
    rows = conn.execute(f"""SELECT task_id, payload, progress FROM {table()}
        WHERE kind=%s AND state IN {ACTIVE}
          AND NOT progress @> '{{"released":true}}'::jsonb {predicate}""",
        (KIND, project) if project else (KIND,))
    return {row["task_id"]: {**row["payload"], **row["progress"]} for row in rows}


def enqueue(conn, project, block, actor, resident_ids):
    existing = next((key for key, item in active(conn, project).items() if item["block"] == block), None)
    if existing:
        return existing
    key = uuid4().hex
    tasks.enqueue(conn, kind=KIND, task_id=key, subject=project, actor=actor,
                  payload={"project": project, "block": block, "actor": actor, "resident_ids": resident_ids})
    return key


def mark(conn, key, field):
    task_store.record(conn, KIND, key, merge={"progress": {field: True}})
