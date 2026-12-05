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


def task_table():
    from management_common.tasks.schema import schema
    return schema() + ".tasks"


class ResourceRegistrationStore:
    """A committed task reserves the provider identity before the provider runs."""
    def __init__(self):
        from .config import resource_database_schema
        self._database = portal_database(schema=resource_database_schema())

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

    def install(self):
        from management_common.tasks import store
        store.install()

    @staticmethod
    def _key(actor, operation_id):
        return hashlib.sha256((actor + '\0' + operation_id).encode()).hexdigest()

    def _find(self, conn, key):
        from management_common.tasks.store import read_task
        return read_task(conn, "resource-registration", key)

    def _validate(self, conn, row, resource_type, payload, actor):
        from management_common.resource.lifecycle import current_lifecycle
        from management_common.state import deletions
        facts = row["payload"]
        if (row["actor"] != actor or facts["resource_type"] != resource_type or
                facts["fingerprint"] != self._fingerprint(resource_type, payload, actor=actor)):
            raise ValueError("Registration operation ID was already used with different arguments")
        if deletions.get(conn, resource_type, row["subject"]):
            raise KeyError(row["subject"])
        if row["state"] in ("failed", "cancelled", "expiring"):
            raise ValueError(row["last_error"] or "Registration has ended")
        if row["state"] != "succeeded" and conn.execute(
            "SELECT %s <= statement_timestamp()", (row["deadline_at"],)
        ).fetchone()[0]:
            raise ValueError("Registration deadline has expired")
        if row["state"] != "succeeded" and facts["scope_id"] != current_lifecycle():
            raise ValueError("Unfinished registration belongs to another resource lifecycle")

    def existing(self, resource_type, payload, *, actor, operation_id):
        if operation_id:
            with self._database.read() as conn:
                row = self._find(conn, self._key(actor, operation_id))
                if row:
                    self._validate(conn,row,resource_type,payload,actor)
                    return row["subject"]
        return None

    def reserve(self, resource_type, payload, *, actor, allocate, operation_id=""):
        from management_common.resource.lifecycle import current_lifecycle
        from management_common.tasks import store
        key = self._key(actor,operation_id or uuid4().hex)
        with self._database.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s,0))",
                         (":resource-registration:"+key,))
            row = self._find(conn,key)
            if row:
                self._validate(conn,row,resource_type,payload,actor)
                return row["subject"], False
            resource_id = allocate()
            facts = {"resource_type":resource_type, "resource_id":resource_id, "scope_id":current_lifecycle(),
                     "request":dict(payload), "fingerprint":self._fingerprint(resource_type,payload,actor=actor)}
            store.enqueue(conn,kind="resource-registration",task_id=key,payload=facts,subject=resource_id,actor=actor)
        return resource_id, True

    def verify_deleted(self, resource_type, payload, *, actor, operation_id, resource_id, connection=None):
        from management_common.state import deletions
        if not actor or not operation_id or not resource_id:
            raise ValueError("Original registration identity is incomplete")
        with nullcontext(connection) if connection is not None else self._database.read() as conn:
            row = self._find(conn,self._key(actor,operation_id))
            if not row:
                raise RegistrationEvidenceMissing("row_not_found")
            found = {"resource_type":row["payload"]["resource_type"], "fingerprint":row["payload"]["fingerprint"],
                     "resource_id":row["subject"], "actor":row["actor"], "completed":row["state"]=="succeeded",
                     "deleted":bool(deletions.get(conn,resource_type,resource_id))}
        expected = dict(resource_type=resource_type,resource_id=resource_id,actor=actor,
                        fingerprint=self._fingerprint(resource_type,payload,actor=actor),completed=True,deleted=True)
        conflicts=[k for k in expected if found[k]!=expected[k]]
        if conflicts:
            raise RegistrationEvidenceConflict(conflicts)
        return found

    def record_failure(self, resource_id, error):
        """Keep the reserved identity retryable until the owning deadline or cancellation."""
        with self._database.transaction() as conn:
            conn.execute(f"""UPDATE {task_table()} SET last_error=%s,updated_at=clock_timestamp()
                WHERE subject=%s AND kind='resource-registration' AND state IN ('queued','running')""",
                (error, resource_id))

    def complete(self, resource_id, *, connection=None):
        from management_common.resource.lifecycle import LifecycleStore
        from management_common.state import deletions
        with nullcontext(connection) if connection is not None else self._database.transaction() as conn:
            row = conn.execute(f"""SELECT payload,state FROM {task_table()} WHERE kind='resource-registration'
                AND subject=%s FOR UPDATE""", (resource_id,)).fetchone()
            if not row:
                return
            if deletions.get(conn,row['payload']['resource_type'],resource_id):
                raise KeyError(resource_id)
            if row['state']=='succeeded':
                return
            if row['state'] in ('failed','cancelled','expiring'):
                raise ValueError("Registration deadline or cancellation has ended this reservation")
            scope=row['payload']['scope_id']
            if scope:
                alloc=f'"{LifecycleStore().db.schema}".allocations'
                conn.execute(f"INSERT INTO {alloc}(resource_id,scope_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                             (resource_id,scope))
                actual=conn.execute(f"SELECT scope_id FROM {alloc} WHERE resource_id=%s",(resource_id,)).fetchone()
                if actual['scope_id']!=scope:
                    raise ValueError("Registration allocation belongs to a different scope")
            conn.execute(f"""UPDATE {task_table()} SET state='succeeded',ended_at=clock_timestamp(),
                updated_at=clock_timestamp(),last_error='',lease_owner=NULL,lease_until=NULL
                WHERE kind='resource-registration' AND subject=%s""",(resource_id,))
