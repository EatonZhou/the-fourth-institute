"""Publish one version of a Resident and confirm its committed resource receipt."""

from __future__ import annotations

import time


from .. import invariant_locks, publication_tasks as tasks, resource_client
from .. import changes
from ..lineage.data_projection_outbox import current
from . import catalog, hatg_credentials


class ResidentResourcePublisher:
    def __init__(self, store, client):
        self.store = store
        self.client = client

    def publish(self, task_id, payload):
        rid = payload["resident_id"]
        claim = tasks.store.current_attempt()
        if not claim or (claim["kind"], claim["task_id"]) != (tasks.PROJECTION, task_id):
            raise RuntimeError("Resident resource publication requires its task lease")
        try:
            record = self.store.residents.resident_record(rid, include_deleted=True)
        except KeyError:
            record = payload["record"]
            if record.get("deleted_at"):
                raise RuntimeError("Resident credential revocation requires a committed tombstone")
        if record.get("deleted_at"):
            hatg_credentials.revoke_resident_credential(rid)
        else:
            catalog.ensure_resident_agent(record)
        self.client.sync_resident_resource_bundles([record], updated_by="society-service")

        self.acknowledge(task_id, payload, claim)

    def acknowledge(self, task_id, payload, claim):
        rid = payload["resident_id"]

        def write(connection):
            identity = connection.execute(
                "SELECT registration_state,deleted_at FROM residents WHERE resident_id=%s FOR UPDATE", (rid,)
            ).fetchone()
            if not identity or identity["deleted_at"] or identity["registration_state"] != "resource_pending":
                return False
            latest = current(connection, rid)
            if (
                not latest
                or latest["task_id"] != task_id
                or latest["payload"]["revision"] != payload["revision"]
            ):
                return False
            if not tasks.store.finish(connection, claim):
                return False
            if tasks.store.read_task(connection, tasks.PROJECTION, task_id)["state"] != "succeeded":
                return False
            connection.execute("UPDATE residents SET registration_state='ready' WHERE resident_id=%s", (rid,))
            self.store.database.after_commit(lambda: changes.resident_changed(rid, scope="identity"))
            return True

        return self.store.database.write(write)

    def _confirm(self, rid, timeout_seconds, tombstone):
        if invariant_locks.lock_held():
            raise RuntimeError("Resident Resource confirmation cannot hold state locks")
        if not tombstone:
            self.store.resident_record(rid)
        elif self.store.resident_deletion(rid) is None:
            raise RuntimeError("Resident Resource deletion points to a non-tombstone projection")
        deadline = time.monotonic() + timeout_seconds
        # A synchronous confirmation competes with the owner's background scanner
        # for the same attempt. Only the holder may call the Resource owner.
        while True:
            with self.store.database.read() as connection:
                row = current(connection, rid, active=True)
                if not row:
                    last = current(connection, rid)
                    if last and last["state"] != "succeeded":
                        raise RuntimeError(last["last_error"] or "Resident publication did not complete")
                    break
            if time.monotonic() >= deadline:
                raise TimeoutError("Resident Resource confirmation is pending")
            if not tasks.run_inline(tasks.PROJECTION, row["task_id"], self.publish):
                time.sleep(min(0.02, max(0, deadline - time.monotonic())))
        if tombstone:
            return
        record = self.store.resident_record(rid)
        if record.get("registration_state") == "resource_pending":
            raise RuntimeError("Resident registration has no publication acknowledgement")
        catalog.ensure_resident_agent(record)
        return record

    def confirm(self, resident_id, *, timeout_seconds=15.0):
        return self._confirm(resident_id, timeout_seconds, False)

    def confirm_tombstone(self, resident_id, *, timeout_seconds=15.0):
        self._confirm(resident_id, timeout_seconds, True)


def run(task_id, payload):
    from ..state_store import get_lineage_data_store

    ResidentResourcePublisher(get_lineage_data_store(), resource_client).publish(task_id, payload)
