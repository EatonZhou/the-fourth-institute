"""Replay and settle Resource's projection releases.

The registry owns the original actor, task identity and recovery state. Workbench
supplies the effect. A session lock serializes consumers of the same resource
without holding a registry transaction across the effect.
"""
from __future__ import annotations

from management_portal.hatg.contracts import InstructionError

from .projection_release_store import KINDS, TABLE, TASK_KIND as TASK_KIND, enqueue_release
from .registry_store import get_registry_store


_COLLECTION, = KINDS


def pending():
    """Inspection includes terminal failures, which cannot be executed again."""
    with get_registry_store().database.read_current() as connection:
        rows = connection.execute(
            f"SELECT document_json FROM {TABLE} ORDER BY revision, document_id"
        ).fetchall()
    return [row["document_json"] for row in rows]


def ready_ids(limit):
    """Bound the actual read. Each retry gets a new revision behind older work."""
    with get_registry_store().database.read_current() as connection:
        rows = connection.execute(
            f"""SELECT document_id FROM {TABLE}
                WHERE document_json->>'status' IS DISTINCT FROM 'failed'
                ORDER BY revision, document_id LIMIT %s""",
            (limit,),
        ).fetchall()
    return [row["document_id"] for row in rows]


def _lock(store, resource_id):
    with store.database.read() as connection:
        key = connection.execute(
            "SELECT hashtextextended(%s,0)",
            (store.database.schema + ":projection-release:" + resource_id,),
        ).fetchone()[0]
    return store.database.advisory_lock(key)


def consume(resource_id, release, *, task_id=None):
    """A stale worker may neither run a replacement's effect nor settle its record."""
    store = get_registry_store()
    with _lock(store, resource_id):
        current = store.get(_COLLECTION, resource_id)
        if current is None or task_id is not None and current.get("task_id") != task_id:
            return None
        if current.get("status") == "failed":
            return current
        failure = None
        try:
            release(resource_id, actor=current["actor"])
        except Exception as error:
            failure = str(error)
            code = error.code if isinstance(error, InstructionError) else (
                "instruction.forbidden" if isinstance(error, PermissionError) else None
            )
        with store.writer(_COLLECTION) as writer:
            latest = writer.get(_COLLECTION, resource_id)
            if latest is None or latest.get("task_id") != current.get("task_id"):
                return None
            if failure is None:
                # A late success still proves completion of this exact effect.
                writer.delete(_COLLECTION, resource_id)
                return {"resource_id": resource_id, "status": "completed"}
            if latest.get("status") == "failed":
                return latest
            latest.update(attempts=latest["attempts"] + 1, error=failure)
            if code:
                latest["error_code"] = code
            else:
                latest.pop("error_code", None)
            writer.put(_COLLECTION, resource_id, latest)
            return {**latest, "status": "retry"}


def expire_release(task_id, payload, reason):
    resource_id = payload["resource_id"]
    with get_registry_store().writer(_COLLECTION) as writer:
        row = writer.get(_COLLECTION, resource_id)
        if row and row.get("task_id") == task_id and row.get("status") != "failed":
            writer.put(_COLLECTION, resource_id, {**row, "status": "failed", "error": reason})


def attach_missing_tasks():
    """Explicit recovery of outstanding records that predate task enrollment."""
    store = get_registry_store()
    added = 0
    for document in pending():
        if document.get("task_id") or document.get("status") == "failed":
            continue
        resource_id = document["resource_id"]
        with _lock(store, resource_id), store.writer(_COLLECTION) as writer:
            current = writer.get(_COLLECTION, resource_id)
            if current and not current.get("task_id") and current.get("status") != "failed":
                writer.put(_COLLECTION, resource_id, enqueue_release(writer.connection, current))
                added += 1
    return {"added_releases": added}
