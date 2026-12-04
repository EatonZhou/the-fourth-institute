"""Durable deadlines for owner registration and directory creation journals."""
from datetime import datetime, timedelta, timezone

from management_common.portal.database import portal_database

from . import business_tasks

REGISTRATION = "resource-registration"
CREATION = "resource-creation"
LIFETIME = timedelta(days=1)


def enqueue_deadline(connection, kind, operation_id, created_at=None, *, subject="", actor=""):
    business_tasks.enqueue(connection, kind=kind, task_id=operation_id, payload={}, subject=subject, actor=actor,
                           deadline_at=(created_at or datetime.now(timezone.utc)) + LIFETIME)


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
        if not conn.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0]:
            evidence.append('missing ' + relation)
        elif conn.execute(f'SELECT 1 FROM {table} WHERE {field}=%s LIMIT 1', (row['resource_id'],)).fetchone():
            evidence.append(relation)
    return evidence


def _registration_store():
    from .registration import ResourceRegistrationStore
    return ResourceRegistrationStore()._database


def check_registration(key, payload):
    with _registration_store().read() as conn:
        row = conn.execute('SELECT 1 FROM resource_registration_operations WHERE operation_id=%s '
                           'AND NOT (completed OR deleted OR failed OR review_required)', (key,)).fetchone()
    return 300 if row else None


def expire_registration(key, payload, reason):
    with _registration_store().transaction() as conn:
        row = conn.execute('SELECT * FROM resource_registration_operations WHERE operation_id=%s '
                           'AND NOT (completed OR deleted OR failed OR review_required) FOR UPDATE', (key,)).fetchone()
        if row:
            evidence = registration_evidence(conn, row)
            # Hold ambiguous ownership for review. Only proven absence is a failed reservation.
            detail = ('registration requires owner review: ' + ', '.join(evidence) if evidence
                      else 'expired registration without owner')
            conn.execute('UPDATE resource_registration_operations SET failed=%s, review_required=%s, '
                         "last_registration_error=concat_ws(' / ',last_registration_error,%s::text) WHERE operation_id=%s",
                         (not evidence, bool(evidence), detail, key))


def check_creation(key, payload):
    with portal_database(schema='directory_lifecycle').read() as conn:
        row = conn.execute('SELECT 1 FROM resource_creations WHERE operation_id=%s AND NOT '
                           '(completed OR cleanup_complete) AND expiry_review IS NULL', (key,)).fetchone()
    return 300 if row else None


def expire_creation(key, payload, reason):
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
    business_tasks.register(REGISTRATION, check_registration, expire_registration)
    business_tasks.register(CREATION, check_creation, expire_creation)
    register_content_handlers()
