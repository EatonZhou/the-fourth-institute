from __future__ import annotations

import json
import threading
from copy import deepcopy
from contextlib import contextmanager

from management_common.terminal_status import TERMINAL_STATUSES
from management_common.portal.database import portal_database
from management_portal.runtime.service_invocation_contract import PLAN_SCHEMA, ServiceInvocationConflict
from management_portal.resources.semantic_search_store import fence_unprepared, invocation_state
from . import service_invocation_storage as storage, service_invocation_tasks as tasks



class ServiceInvocationStore:
    def __init__(self, database=None):
        self.database = database if database is not None else portal_database(schema="service_invocations")

    def install(self):
        with self.database.install_schema() as connection:
            connection.executescript(storage.DDL)

    @contextmanager
    def transaction(self, key):
        with self.database.transaction() as connection:
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s, 0))",
                (":" + json.dumps(key[:3], ensure_ascii=False),),
            )
            tasks.require_current_attempt(connection, key)
            yield connection

    @staticmethod
    def key(job, surface):
        return (job["created_by"], surface, job["search_id"], job["run_generation"])

    def _read(self, connection, key):
        record = storage.decode(connection, connection.execute('SELECT * FROM service_invocations WHERE actor=%s AND surface=%s AND search_id=%s AND generation=%s', key).fetchone())
        if record and (
            not isinstance(record.get("batches"), list)
            or not record["batches"]
        ):
            raise ServiceInvocationConflict(
                "persisted service invocation does not match its contract"
            )
        return record

    @staticmethod
    def _write(connection, key, record):
        storage.write(connection, key, record)

    @staticmethod
    def _fence(connection, key, record):
        fence = connection.execute(
            'SELECT fence_reason AS reason FROM service_invocations WHERE actor=%s AND surface=%s AND search_id=%s AND generation=%s',
            key,
        ).fetchone()
        if fence and fence['reason']:
            reason = str(fence["reason"] or "").strip()
            if not reason:
                raise ServiceInvocationConflict(
                    "service invocation fence requires a reason"
                )
            return reason
        return ""

    def _set_fence_reason(self, connection, key, record, reason, *, error=""):
        if record is None:
            return fence_unprepared(connection,*key,reason,error)
        # First termination wins.
        previous = self._fence(connection, key, record or {})
        reason = previous or reason
        if record:
            connection.execute("""UPDATE service_invocations SET fence_reason=%s WHERE actor=%s AND surface=%s
                               AND search_id=%s AND generation=%s AND fence_reason IS NULL""", (reason, *key))
            tasks.update(connection, key, reason, reason in {"deleted", "cancelled", "superseded"}, reason=error, fenced=True)
            tasks.enqueue_cancellations(connection, key, record)
        return reason

    def _projection_fields(self, connection, key, record, *, lock=False):
        head = invocation_state(connection, *key[:3],lock=lock)
        fence = self._fence(connection, key, record)
        if not fence:
            if not head:
                fence = "deleted"
            elif head["generation"] != key[3] and record.get("status") != "completed":
                fence = "superseded"
            elif head["state"] == "failed":
                fence = "failed"
            elif head["cancel_requested_at"] or head["state"] == "cancelled":
                fence = "cancelled"
        return {"is_current_generation": bool(head and head["generation"] == key[3] and fence != "deleted"),
                "fenced": bool(fence), "fence_reason": fence}

    def _project(self, connection, key, record):
        fields = self._projection_fields(connection, key, record)
        record = deepcopy(record)
        record.update(fields)
        for batch in record["batches"]:
            batch.update(fields)
        fence = fields["fence_reason"]
        if fence in {"failed", "cancelled", "deleted", "superseded"}:
            record["status"] = "cancelled" if fence == "deleted" else fence
        return record

    def _project_batch(self, connection, key, record, batch):
        return {**deepcopy(batch), **self._projection_fields(connection, key, record)}

    def get(self, job, surface):
        key = self.key(job, surface)
        with self.database.snapshot() as connection:
            record = self._read(connection, key)
            return self._project(connection, key, record) if record else None

    def read_plan(self, job, surface):
        """Read one committed plan and its fences without initializing storage."""
        key = self.key(job, surface)
        # The plan and its fence projection come from one snapshot.
        with self.database.snapshot() as connection:
            record = self._read(connection, key)
            if record is None:
                return None
            for item in (record, *record["batches"]):
                identity = tuple(item.get(field) for field in (
                    "created_by", "surface", "search_id", "run_generation",
                ))
                if identity != key or type(item.get("run_generation")) is not int:
                    raise ServiceInvocationConflict("stored plan identity does not match the requested search generation")
            return self._project(connection, key, record)

    def reserve(self, job, surface, record):
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            existing = self._read(connection, key)
            if existing:
                if existing["plan_fingerprint"] != record["plan_fingerprint"]:
                    raise ServiceInvocationConflict("search generation batch plan changed")
                return self._project(connection, key, existing)
            if self._fence(connection, key, record):
                raise ServiceInvocationConflict("search run was fenced before preparation")
            head = invocation_state(connection, *key[:3], lock=True)
            if not head or key[3] != head["generation"] or head["cancel_requested_at"] or head["state"] in {"failed","cancelled"}:
                raise ServiceInvocationConflict("search run was fenced before preparation")
            previous = connection.execute('SELECT generation FROM service_invocations WHERE actor=%s AND surface=%s AND search_id=%s AND generation<%s', key).fetchall()
            for row in previous:
                previous_key = (*key[:3], row["generation"])
                old = self._read(connection, previous_key)
                if old["status"] != "completed":
                    self._set_fence_reason(connection, previous_key, old, "superseded")
            storage.write(connection, key, record, insert=True)
            return self._project(connection, key, record)

    @staticmethod
    def _batch(record, batch_id, fingerprint):
        if not record:
            raise KeyError("service invocation not found")
        if record["plan_fingerprint"] != fingerprint:
            raise ServiceInvocationConflict("search batch plan fingerprint changed")
        for batch in record["batches"]:
            if batch["batch_id"] == batch_id:
                return batch
        raise KeyError("batch is not in the frozen plan")

    @staticmethod
    def _aggregate(record):
        states = [batch["status"] for batch in record["batches"]]
        if all(state == "completed" for state in states):
            status = "completed"
        elif "failed" in states:
            status = "failed"
        elif "cancelled" in states:
            status = "cancelled"
        elif all(state == "prepared" for state in states):
            status = "prepared"
        else:
            status = "running"
        record["status"] = states[0] if len(states) == 1 else status

    def get_batch(self, job, surface, batch_id, fingerprint):
        key = self.key(job, surface)
        with self.database.snapshot() as connection:
            record = self._read(connection, key)
            batch = self._batch(record, batch_id, fingerprint)
            return self._project_batch(connection, key, record, batch)

    def claim_dispatch(self, job, surface, batch_id, fingerprint):
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            record = self._read(connection, key)
            if not record or self._projection_fields(connection,key,record,lock=True)["fenced"]:
                raise ServiceInvocationConflict("search was fenced before dispatch")
            batch = self._batch(record, batch_id, fingerprint)
            if batch["status"] != "prepared":
                return False
            batch["status"] = "dispatching"
            self._aggregate(record)
            self._write(connection, key, record)
            return True

    def observe(self, job, surface, batch_id, fingerprint, status):
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            record = self._read(connection, key)
            if record is None:
                raise KeyError("service invocation not found")
            batch = self._batch(record, batch_id, fingerprint)
            if batch["status"] not in TERMINAL_STATUSES and batch["status"] != status:
                batch["status"] = status
                self._aggregate(record)
                self._write(connection, key, record)
            return self._project_batch(connection, key, record, batch)

    def cancel(self, job, surface, *, deleted=False):
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            record = self._read(connection, key)
            reason = self._set_fence_reason(connection, key, record, "deleted" if deleted else "cancelled")
            if deleted:
                rows = connection.execute('SELECT generation FROM service_invocations WHERE actor=%s AND surface=%s AND search_id=%s AND generation<>%s', key).fetchall()
                for row in rows:
                    target_key = (*key[:3], row["generation"])
                    target = self._read(connection, target_key)
                    self._set_fence_reason(connection, target_key, target, "deleted")
            if record:
                record = self._read(connection, key)
            return {"receipt": self._project(connection, key, record) if record else None,
                    "fenced": True, "fence_reason": reason}

    def fail(self, job, surface, fingerprint="", *, reason=""):
        if not isinstance(fingerprint, str):
            raise ValueError("plan_fingerprint must be a string")
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            record = self._read(connection, key)
            if fingerprint and record is None:
                raise KeyError("service invocation not found")
            if fingerprint and record["plan_fingerprint"] != fingerprint:
                raise ServiceInvocationConflict("search batch plan fingerprint changed")
            reason = self._set_fence_reason(connection, key, record, "failed", error=reason)
            return {"receipt": self._project(connection, key, record) if record else None,
                    "fenced": True, "fence_reason": reason}

    def cancellation_targets(self, job, surface):
        key = self.key(job, surface)
        with self.database.snapshot() as connection:
            rows = connection.execute('SELECT generation FROM service_invocations WHERE actor=%s AND surface=%s AND search_id=%s', key[:3]).fetchall()
            targets = []
            for row in rows:
                target_key = (*key[:3], row["generation"])
                record = self._read(connection, target_key)
                if not self._fence(connection, target_key, record):
                    continue
                for batch in record["batches"]:
                    if batch["status"] not in TERMINAL_STATUSES | {"prepared"} and not batch.get("cancel_delivered"):
                        targets.append(deepcopy(batch))
            return targets

    def mark_cancelled(self, job, surface, batch_id, fingerprint):
        key = self.key(job, surface)
        with self.transaction(key) as connection:
            record = self._read(connection, key)
            batch = self._batch(record, batch_id, fingerprint)
            batch["cancel_delivered"] = True
            self._write(connection, key, record)


_STORES = {}
_STORE_LOCK = threading.Lock()


def get_store():
    """One store per database/schema in each service process."""
    database = portal_database(schema="service_invocations")
    with _STORE_LOCK:
        if database.identity not in _STORES:
            _STORES[database.identity] = ServiceInvocationStore(database)
        return _STORES[database.identity]


def _cancel_pending(job, surface):
    from .resident.handoff import cancel_resident_invocation
    failures = []
    for batch in get_store().cancellation_targets(job, surface):
        try:
            cancel_resident_invocation(batch["resident_id"], batch["created_by"], batch["message_id"])
        except KeyError:
            continue
        except Exception as exc:
            failures.append(str(exc))
            continue
        get_store().mark_cancelled(batch, surface, batch["batch_id"], batch["plan_fingerprint"])
    if failures:
        raise RuntimeError("parent fenced but Resident input cancellation is pending: " + "; ".join(failures))


def cleanup_invocations(objects, cause):
    from management_common.state import deletions
    from .research_state import INVOCATION_REFERENCES

    store = get_store()
    for rule in INVOCATION_REFERENCES:
        ids = [obj["resource_id"] for obj in objects if obj["kind"] == rule.kind]
        if not ids:
            continue
        source = "(SELECT %s::text AS kind, unnest(%s::text[]) AS resource_id)"
        with store.database.read() as conn:
            rows = conn.execute(f"""SELECT actor,surface,search_id,generation FROM service_invocations t
                WHERE {rule.matches(source)} ORDER BY actor,surface,search_id,generation""", (rule.kind, ids)).fetchall()
        for row in rows:
            key = tuple(row[field] for field in storage.KEY_FIELDS)
            job = tasks.payload(key)
            with store.transaction(key) as conn:
                record = store._read(conn, key)
                if record is None:
                    continue
                store._set_fence_reason(conn, key, record, "deleted")
            _cancel_pending(job, key[1])
            with store.transaction(key) as conn:
                record = store._read(conn, key)
                # A deleted Resident cannot accept an in-flight delivery. For every
                # live recipient a missing input may still be racing dispatch.
                retired_recipient = record and deletions.get(conn, "resident", record["resident_id"])
                if record and not retired_recipient and any(batch["status"] not in TERMINAL_STATUSES | {"prepared"}
                                  and not batch.get("cancel_delivered") for batch in record["batches"]):
                    raise RuntimeError("Waiting for invocation cancellation acknowledgement")
                conn.execute("DELETE FROM service_invocations WHERE (actor,surface,search_id,generation)=(%s,%s,%s,%s)", key)
