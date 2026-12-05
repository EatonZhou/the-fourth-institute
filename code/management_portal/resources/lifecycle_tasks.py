"""Durable deadlines for owner registration and directory creation journals."""
from copy import deepcopy
from datetime import timedelta

from management_common.clock import utc_now
import re

from management_common.portal.database import portal_database

from management_common.tasks import runtime as task_runtime, store as task_store
from management_common.tasks.schema import ACTIVE

REGISTRATION = "resource-registration"
CREATION = "resource-creation"
LIFETIME = timedelta(days=1)


def enqueue_deadline(connection, kind, operation_id, created_at=None, *, subject="", actor=""):
    task_store.enqueue(connection, kind=kind, task_id=operation_id, payload={}, subject=subject, actor=actor,
                           deadline_at=(created_at or utc_now()) + LIFETIME)


def archive_completed_creation(connection, document, *, deletion_cause=None, keep_document=True):
    """Keep the proven creation generation, including projects created under a scope."""
    from management_common.tasks import store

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


def registration_evidence(conn, row):
    """Use the owning relations. An unavailable owner cannot prove absence."""
    from management_common.knowledge.resource_types import MARKDOWN_REGISTERABLE_RESOURCE_TYPES

    kind = row['resource_type']
    checks = [('resource_registry', 'current_resource_documents', 'document_id'),
              ('resource_registry', 'deleted_identities', 'resource_id'),
              ('resource_lifecycle', 'allocations', 'resource_id'),
              ('directory_lifecycle', 'resource_creations', 'resource_id')]
    other_owners = {'tool': ('resource_registry', 'tool_records', 'resource_id'),
                    'workbench': ('workbenches', 'apps', 'id'),
                    'mailbox_todo': ('portal_ui', 'mailbox_todos', 'todo_id')}
    if kind in other_owners:
        checks.append(other_owners[kind])
    elif kind not in {*MARKDOWN_REGISTERABLE_RESOURCE_TYPES, 'report', 'experiment', 'paper', 'article', 'repo'}:
        return ['unknown registration owner']
    evidence = []
    for domain, relation, field in checks:
        table = f'"{portal_database(schema=domain).schema}".{relation}'
        if not conn.execute('SELECT to_regclass(%s) AS relation', (table,)).fetchone()['relation']:
            evidence.append('missing ' + relation)
        elif conn.execute(f'SELECT 1 FROM {table} WHERE {field}=%s LIMIT 1', (row['resource_id'],)).fetchone():
            evidence.append(relation)
    return evidence


def _registration_store():
    from .registration import ResourceRegistrationStore
    return ResourceRegistrationStore()._database


def check_registration(key, payload):
    # A provider commits the receipt when its business registration commits.
    return 300


def expire_registration(key, payload, reason):
    from management_common.tasks import store
    with _registration_store().transaction() as conn:
        job=store.current_attempt()
        if job is None or job["kind"]!=REGISTRATION or job["task_id"]!=key or job["state"]!="expiring":
            raise RuntimeError("Registration expiry requires its leased attempt")
        evidence=registration_evidence(conn,job["payload"])
        detail=("Registration requires owner review: "+", ".join(evidence) if evidence
                else "Registration expired without owner")
        store.finish(conn,job,state="failed",error=detail)


def check_creation(key, payload):
    if payload.get("society_creation"):
        # Registration commits its own task. Absence of a directory journal
        # is expected between preallocation and prepare, and proves no outcome.
        return 300
    with portal_database(schema='directory_lifecycle').read() as conn:
        row = conn.execute('SELECT 1 FROM resource_creations WHERE operation_id=%s AND NOT '
                           '(completed OR cleanup_complete) AND expiry_review IS NULL', (key,)).fetchone()
    return 300 if row else None


def expire_creation(key, payload, reason):
    if payload.get("society_creation"):
        import hashlib
        from management_common.tasks import store

        job = store.current_attempt()
        if not job or (job["kind"], job["task_id"], job["state"]) != (CREATION, key, "expiring"):
            raise ValueError("Resident allocation expiry requires its own leased attempt")
        db = portal_database(schema="directory_lifecycle")
        lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        with db.advisory_lock(lock, blocking=False) as acquired, db.transaction() as conn:
            if not acquired:
                raise RuntimeError("Resident allocation writer still active")
            # A live compensation step must match the complete frozen operation,
            # not just a Resident ID that another admission also references.
            compensation = conn.execute(f"""SELECT task_id FROM {store.task_table()}
                WHERE kind='society.registration_compensation' AND owner_service='SocietyService'
                AND task_id=%s AND subject=%s AND state IN {ACTIVE}
                AND (progress->>'next_step')::integer=0 AND progress#>>'{{steps,0,kind}}'='registration_abort'
                AND progress#>>'{{steps,0,creation_operation_id}}'=%s
                AND progress#>>'{{steps,0,actor}}'=%s AND progress#>>'{{steps,0,record,resident_id}}'=%s
                FOR SHARE""", (key,job["subject"],key,job["actor"],job["subject"])).fetchone()
            if compensation:
                store.finish(conn, job, state="succeeded", result_ref={**job["result_ref"],
                             "allocation_owner":"society.registration_compensation"})
                return
            # ResourceService owns file claims. Only the Society commit can
            # attest registration, even when a filesystem journal exists.
            journal = conn.execute("SELECT operation_id FROM resource_creations WHERE resource_id=%s",
                                   (job["subject"],)).fetchone()
            detail = ("Resident allocation expired before directory preparation" if not journal else
                      "Directory journal exists without confirmed Resident registration")
            detail += "; manual owner review required"
            store.finish(conn, job, state="failed", error=detail,
                         result_ref={**job["result_ref"], "allocation_review":detail})
        return
    from .creation import finish_unregistered_creation
    try:
        finish_unregistered_creation(key)
    except (ValueError, FileExistsError) as exc:
        with portal_database(schema='directory_lifecycle').transaction() as conn:
            conn.execute('UPDATE resource_creations SET expiry_review=%s WHERE operation_id=%s '
                         'AND NOT (completed OR cleanup_complete) AND expiry_review IS NULL',
                         ('Directory ownership review required: ' + type(exc).__name__, key))


def register_handlers():
    from .content_changes import register_handlers as register_content_handlers
    task_runtime.register(REGISTRATION, check_registration, expire_registration)
    task_runtime.register(CREATION, check_creation, expire_creation)
    register_content_handlers()
