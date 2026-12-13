"""Deadlines and completion evidence for durable registration and creation operations."""
import re
from copy import deepcopy
from datetime import timedelta

from management_common.clock import utc_now
from management_common.tasks import store


REGISTRATION = "resource-registration"
CREATION = "resource-creation"
LIFETIME = timedelta(days=1)


def enqueue_deadline(connection, kind, operation_id, created_at=None, *, subject="", actor=""):
    store.enqueue(connection, kind=kind, task_id=operation_id, payload={}, subject=subject, actor=actor,
                  deadline_at=(created_at or utc_now()) + LIFETIME)


def archive_completed_creation(connection, document, *, deletion_cause=None, keep_document=True):
    """Keep the proven creation generation, including projects created under a scope."""
    key = document["operation_id"]
    if not (key and document["actor"] and document["resource_id"] and document["completed"]
            and not document["aborted"]):
        raise ValueError("Unverified retired creation " + key)
    receipt = {"retired": True}
    if deletion_cause:
        receipt["deletion_cause"] = deletion_cause
    if keep_document:
        archived = deepcopy(document)
        for artifact in archived.get("artifacts", []):
            writer = artifact.get("writer")
            if writer is None:
                continue
            if (not isinstance(writer, dict) or set(writer) != {"token", "process", "ended"}
                    or writer["ended"] is not True or not isinstance(writer["token"], str)
                    or not re.fullmatch(r"[0-9a-f]{32}", writer["token"])):
                raise ValueError("Creation writer has no verified end receipt")
            # The live ownership token is a locally minted generation ID. Preserve
            # its provenance under an explicit name in immutable task evidence.
            writer["generation"] = writer.pop("token")
        receipt["creation"] = archived
    subject, actor = document["resource_id"], document["actor"]
    dates = {}
    if (document.get("scope_id") or deletion_cause) and not store.locked_task(connection, CREATION, key):
        from management_common.database.time import instant
        created = instant(document["created_at"])
        if store.enqueue(connection, kind=CREATION, task_id=key, subject=subject, actor=actor,
                         payload={}, deadline_at=created + LIFETIME):
            dates["created_at"] = created
    match = store.Match(actor=actor, subjects=(subject,), uncancelled=True,
                        states=("queued", "running", "succeeded"))
    job = store.locked_task(connection, CREATION, key, match=match)
    if (not job or job["payload"] or any(
        field in job["result_ref"] and job["result_ref"][field] != receipt.get(field)
        for field in ("creation", "deletion_cause")
    )):
        raise ValueError("Retired creation conflicts with its original task: " + key)
    store.record(connection, CREATION, key, match=match, terminal="succeeded",
                 values=dates, merge={"result_ref": receipt})


def retired_project_creation(connection, resource_id, cause):
    from management_common.tasks.schema import task_table

    rows = connection.execute(f"""
        SELECT task_id,actor,state,owner_service,result_ref FROM {task_table()}
        WHERE kind=%s AND subject=%s AND result_ref->>'deletion_cause'=%s
        """, (CREATION, resource_id, cause)).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous Project creation receipt: " + resource_id)
    job = rows[0]
    document = job["result_ref"].get("creation") or {}
    if (job["owner_service"] != "ResourceService" or job["state"] != "succeeded"
            or job["result_ref"].get("retired") is not True
            or (document.get("resource_id"), document.get("actor"), document.get("operation_id"))
            != (resource_id, job["actor"], job["task_id"])):
        raise ValueError("Invalid retired Project creation receipt: " + resource_id)
    return document
