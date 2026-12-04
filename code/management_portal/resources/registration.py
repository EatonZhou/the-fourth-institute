from __future__ import annotations

from management_common.canonical_json import canonical_json
import hashlib
import threading
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from uuid import uuid4
from collections.abc import Callable, Mapping
from typing import Any

from management_common.portal.database import portal_database


_RESERVATION = ContextVar('resource_registration_reservation', default=None)


@contextmanager
def reserved_registration(store, resource_id):
    token = _RESERVATION.set((store, resource_id) if resource_id else None)
    try:
        yield
    finally:
        _RESERVATION.reset(token)


def complete_reserved(resource_id, connection):
    """Enlist only this invocation's verified reservation in the owner write."""
    reservation = _RESERVATION.get()
    if reservation is not None and reservation[1] == resource_id:
        reservation[0].complete(resource_id, connection=connection)


class RegistrationEvidenceMissing(KeyError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__('Original registration ledger is missing: ' + reason)


class RegistrationEvidenceConflict(ValueError):
    def __init__(self, fields):
        self.fields = fields
        super().__init__('Original registration ledger conflicts with recovery evidence')


def initialize_registration_schema(connection, schema=None):
    """Initialize the current schema for explicit registration request identities."""
    table = f'"{schema}".resource_registration_operations' if schema else 'resource_registration_operations'
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
        operation_id TEXT PRIMARY KEY,
        fingerprint TEXT NOT NULL,
        resource_type TEXT NOT NULL,
        actor TEXT NOT NULL,
        resource_id TEXT NOT NULL UNIQUE,
        scope_id TEXT NOT NULL,
        completed BOOLEAN NOT NULL DEFAULT FALSE,
        deleted BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )''')
    connection.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS last_registration_error TEXT, "
                       "ADD COLUMN IF NOT EXISTS failed BOOLEAN NOT NULL DEFAULT FALSE, "
                       "ADD COLUMN IF NOT EXISTS review_required BOOLEAN NOT NULL DEFAULT FALSE")


class ResourceRegistrationStore:
    """ResourceService-owned idempotency ledger for resource creation."""

    def __init__(self) -> None:
        from .config import resource_database_schema

        self._database = portal_database(schema=resource_database_schema())
        self._schema_lock = threading.Lock()
        self._schema_ready = False

    @staticmethod
    def _fingerprint(
        resource_type: str,
        payload: Mapping[str, Any],
        *,
        actor: str,
    ) -> str:
        try:
            canonical = canonical_json({
                    "actor": actor,
                    "payload": dict(payload),
                    "resource_type": resource_type,
                })
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "service-managed resource registration payload must be JSON-compatible"
            ) from exc
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _ensure_schema(connection) -> None:
        initialize_registration_schema(connection)

    def install(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            # Only the one-time DDL needs a schema-wide lock. Registrations
            # for different operations must not serialize behind it.
            with self._database.install_schema() as connection:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(current_schema(), 0))"
                )
                self._ensure_schema(connection)
            self._schema_ready = True

    def existing(self, resource_type, payload, *, actor, operation_id):
        """Resolve an explicit creation retry before domain-level deduplication."""
        if not operation_id:
            return None
        key = hashlib.sha256((actor + '\0' + operation_id).encode()).hexdigest()
        with self._database.read() as connection:
            row = connection.execute(
                'SELECT resource_id, fingerprint, deleted, scope_id, completed '
                'FROM resource_registration_operations WHERE operation_id=%s', (key,),
            ).fetchone()
        if row is None:
            return None
        self._validate(row, self._fingerprint(resource_type, payload, actor=actor))
        return str(row['resource_id'])

    def verify_deleted(self, resource_type, payload, *, actor, operation_id, resource_id, connection=None):
        """Read original registration proof without reviving its replay fence.

        Legacy providers may never have used this ledger. Absence is an explicit
        recovery evidence gap, never permission to synthesize an allocation.
        """
        if not actor or not operation_id or not resource_id:
            raise ValueError('Original registration identity is incomplete')
        key = hashlib.sha256((actor + '\0' + operation_id).encode()).hexdigest()
        table = f'"{self._database.schema}".resource_registration_operations'
        with nullcontext(connection) if connection is not None else self._database.read() as conn:
            if conn.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
                raise RegistrationEvidenceMissing('table_not_found')
            row = conn.execute(f'SELECT actor,resource_type,resource_id,fingerprint,completed,deleted '
                               f'FROM {table} WHERE operation_id=%s', (key,)).fetchone()
        if row is None:
            raise RegistrationEvidenceMissing('row_not_found')
        expected = (actor, resource_type, resource_id, self._fingerprint(resource_type, payload, actor=actor))
        actual = tuple(row[name] for name in ('actor', 'resource_type', 'resource_id', 'fingerprint'))
        conflicts = [name for name, found, wanted in zip(
            ('actor', 'resource_type', 'resource_id', 'fingerprint'), actual, expected) if found != wanted]
        conflicts += [name for name in ('completed', 'deleted') if not row[name]]
        if conflicts:
            raise RegistrationEvidenceConflict(conflicts)
        return {name: row[name] for name in ('actor', 'resource_type', 'resource_id', 'fingerprint', 'completed', 'deleted')}

    @staticmethod
    def _validate(row, fingerprint):
        from management_common.resource.lifecycle import current_lifecycle
        if row['fingerprint'] != fingerprint:
            raise ValueError('Registration operation ID was already used with different arguments')
        if row['deleted']:
            raise KeyError(row['resource_id'])
        if not row['completed'] and row['scope_id'] != current_lifecycle():
            raise ValueError('Unfinished registration belongs to another resource lifecycle')

    def reserve(
        self,
        resource_type: str,
        payload: Mapping[str, Any],
        *,
        actor: str,
        allocate: Callable[[], str],
        operation_id: str = "",
    ) -> tuple[str, bool]:
        fingerprint = self._fingerprint(resource_type, payload, actor=actor)
        operation_id = hashlib.sha256((actor + '\0' + (operation_id or uuid4().hex)).encode()).hexdigest()
        from management_common.resource.lifecycle import current_lifecycle
        with self._database.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s,0))',
                               (':resource-registration:' + operation_id,))
            row = connection.execute(
                'SELECT resource_id, fingerprint, deleted, scope_id, completed FROM resource_registration_operations WHERE operation_id = %s',
                (operation_id,),
            ).fetchone()
            created = row is None
            if row is not None:
                self._validate(row, fingerprint)
            else:
                resource_id = allocate()
                row = connection.execute(
                    'INSERT INTO resource_registration_operations '
                    '(operation_id, fingerprint, resource_type, actor, resource_id, scope_id) '
                    'VALUES (%s,%s,%s,%s,%s,%s) RETURNING resource_id',
                    (operation_id, fingerprint, resource_type, actor, resource_id, current_lifecycle()),
                ).fetchone()
                from .lifecycle_tasks import enqueue_deadline, REGISTRATION
                enqueue_deadline(connection, REGISTRATION, operation_id, subject=resource_id, actor=actor)
            connection.commit()
            return str(row[0]), created

    def record_failure(self, resource_id: str, error: str, *, failed=False) -> None:
        """Keep the replay identity even when the provider reports an error."""
        with self._database.transaction() as conn:
            conn.execute('UPDATE resource_registration_operations SET last_registration_error=%s, failed=failed OR %s '
                         'WHERE resource_id=%s AND NOT completed AND NOT deleted', (error, failed, resource_id))

    def complete(self, resource_id: str, *, connection=None) -> None:
        """Preserve the original scope for providers without a filesystem intent.

        Directory creators already enlist this allocation in their owner
        transaction. The conflict-safe insertion here does not transfer it.
        """
        from management_common.resource.lifecycle import LifecycleStore
        lifecycle = LifecycleStore()
        table = f'"{self._database.schema}".resource_registration_operations'
        with nullcontext(connection) if connection is not None else self._database.connect() as conn:
            row = conn.execute(f'SELECT scope_id, completed, deleted FROM {table} '
                               'WHERE resource_id=%s FOR UPDATE', (resource_id,)).fetchone()
            if row is None:
                return
            if row['deleted']:
                raise KeyError(resource_id)
            if row['completed']:
                return
            if row['scope_id']:
                conn.execute(f'INSERT INTO "{lifecycle.db.schema}".allocations(resource_id,scope_id) '
                             'VALUES (%s,%s) ON CONFLICT DO NOTHING', (resource_id, row['scope_id']))
            conn.execute(f'UPDATE {table} SET completed=TRUE,failed=FALSE,review_required=FALSE,last_registration_error=NULL WHERE resource_id=%s', (resource_id,))

    def forget(self, resource_id: str, *, connection=None) -> None:
        table = f'"{self._database.schema}".resource_registration_operations'
        with nullcontext(connection) if connection is not None else self._database.transaction() as conn:
            conn.execute(f'UPDATE {table} SET deleted=TRUE WHERE resource_id=%s', (resource_id,))
