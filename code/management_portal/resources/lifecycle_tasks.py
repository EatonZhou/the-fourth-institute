"""Durable deadlines for owner registration and directory creation journals."""
from management_common.portal.database import portal_database

from management_common.tasks import runtime as task_runtime
from management_common.tasks.schema import ACTIVE

from .lifecycle_receipts import (
    CREATION,
    LIFETIME as LIFETIME,
    REGISTRATION,
    archive_completed_creation as archive_completed_creation,
    enqueue_deadline as enqueue_deadline,
    retired_project_creation as retired_project_creation,
)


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
