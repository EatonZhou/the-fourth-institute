"""SocietyService task handlers for an admitted native unit. Recovery never relaunches it."""
from management_common.clock import utc_now

from management_common.tasks import store as task_store

from datetime import datetime, timedelta
import json
import sys
import time

from management_common.tasks.attempts import observation_delay

from . import events, runtime, service, store, tasks


def reconcile(identifier, payload):
    record = store.get(identifier)
    if not record or record["status"] in service.TERMINAL:
        return None
    result_file = runtime.RUN_ROOT / identifier / "result.json"
    update = None
    age = time.time() - datetime.fromisoformat(record["started_at"]).timestamp()
    if result_file.is_file():
        update = json.loads(result_file.read_text(encoding="utf-8"))
    elif record.get("cancel_requested"):
        service.cancel(identifier, record["caller_id"], lineage_id=record["lineage_id"])
        return None if store.get(identifier)["status"] in service.TERMINAL else observation_delay()
    elif age > 20:
        # Linux owns the deterministic unit name even when the process died
        # before persisting its launch acknowledgement. Allow launch to return first.
        observed = record
        if sys.platform == "linux" and age > 90 and not record.get("unit"):
            observed = {**record, "unit": "portal-script-" + identifier}
        state = service.running_state(observed)
        if result_file.is_file():
            update = json.loads(result_file.read_text(encoding="utf-8"))
        elif state == "stopped":
            timeout = record.get("timeout_seconds")
            update = {
                "status": "timed_out" if timeout is not None and age >= timeout else "lost",
                "finished_at": service.now(),
                "duration_seconds": age,
                "error_code": "script.result_missing",
            }
        elif state == "running" and record.get("timeout_seconds") is None:
            with store.domain().transaction() as c:
                match = task_store.Match(attempt=task_store.current_attempt(), states=task_store.OPEN_STATES)
                job = task_store.locked_task(c, tasks.RUN, identifier, match=match)
                now = c.execute("SELECT now() AS observed").fetchone()["observed"]
                if job and job["deadline_at"] < now + timedelta(hours=1):
                    task_store.record(c, tasks.RUN, identifier, match=match,
                                      values={"deadline_at": now + timedelta(days=1)}, touch=False)
    if update:
        with store.edit(identifier) as row:
            if row and row["status"] == "running":
                row.update(
                    json.loads(result_file.read_text(encoding="utf-8")) if result_file.is_file() else update
                )
        return None
    return observation_delay()


def expire_run(identifier, payload, reason):
    if reconcile(identifier, payload) is None:
        return
    row = store.get(identifier)
    result_file = runtime.RUN_ROOT / identifier / "result.json"
    if row and row.get("timeout_seconds") and service.running_state(row) == "running":
        if service._stop_run(row, result_file) and (
            result_file.is_file() or service.running_state(row) == "stopped"
        ):
            with store.edit(identifier) as saved:
                if saved and saved["status"] == "running":
                    result = {
                        "status": "timed_out",
                        "finished_at": service.now(),
                        "error_code": "script.timeout",
                        "duration_seconds": time.time()
                        - datetime.fromisoformat(row["started_at"]).timestamp(),
                    }
                    if result_file.is_file():
                        result = json.loads(result_file.read_text(encoding="utf-8"))
                    saved.update(result)
            return
    # An unavailable manager cannot establish death. The scanner retries expiry;
    # an untimed unit observed alive has already extended its observation horizon.
    raise RuntimeError("Script unit has no confirmed terminal result")


def deliver(identifier, payload):
    record = store.get(identifier)
    if not record or record.get("notified"):
        return
    if record["status"] not in service.TERMINAL:
        raise RuntimeError("Missing native script terminal result")
    with store.domain().transaction() as c:
        tasks.require_current_attempt(c, identifier)
    service.revoke(record)
    events.publish(record)
    with store.domain().transaction() as c:
        tasks.require_current_attempt(c, identifier)
        tasks.delivered(c, identifier)


def deliver_before_deletion(identifier):
    """Claim a due event before removing the business facts used to publish it."""
    from uuid import uuid4
    from management_common.tasks import store as queue
    from management_common.tasks.attempts import attempt_scope
    with store.domain().transaction() as c:
        row = queue.read_task(c, tasks.DELIVERY, identifier)
        if not row or row["state"] == "succeeded":
            return
        claim = dict(owner_service="SocietyService", lease_seconds=30)
        holder = uuid4().hex
        job = queue.claim_one(c, holder, tasks.DELIVERY, identifier, **claim)
        if not job:
            job = queue.claim_one(c, holder, tasks.DELIVERY, identifier, expired=True, **claim)
    if job:
        with attempt_scope(job):
            deliver(identifier, {})
    remaining = store.get(identifier)
    if remaining and not remaining["notified"]:
        raise RuntimeError("Script completion delivery pending before deleting its results")


def expire_delivery(identifier, payload, reason):
    deliver(identifier, payload)


def retain(identifier, payload):
    record = store.get(identifier)
    if not record:
        return
    age = (utc_now() - datetime.fromisoformat(record["finished_at"])).total_seconds()
    if age < store.ARTIFACT_RETENTION_DAYS * 86400:
        return max(1, store.ARTIFACT_RETENTION_DAYS * 86400 - age)
    store.expire_artifacts(identifier)
    if age <= store.RECORD_RETENTION_DAYS * 86400:
        return max(1, store.RECORD_RETENTION_DAYS * 86400 - age + 1)
    if not store.delete_expired(identifier):
        return 3600


def expire_retention(identifier, payload, reason):
    if retain(identifier, payload):
        raise RuntimeError("Script completion delivery pending before retention")
    # Cleanup succeeded even if the service was offline until after the deadline.
    with store.domain().transaction() as c:
        tasks.require_current_attempt(c, identifier)
        task_store.record(c, tasks.RETENTION, identifier, terminal="succeeded", match=task_store.Match(states=task_store.OPEN_STATES),
                          values={"last_error": ""})


def register_handlers():
    from management_common.tasks.runtime import register

    register(tasks.RUN, reconcile, expire_run, on_cancel=reconcile)
    register(tasks.DELIVERY, deliver, expire_delivery)
    register(tasks.RETENTION, retain, expire_retention)


def delete_scoped_script_run(identifier, scope_id):
    """Retire a closed test allocation and finish its directory effect in Society."""
    from management_common.resource.lifecycle import LifecycleStore
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.directory.retention import enqueue_directory_cleanup
    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if not scope or scope["state"] != "closing" or not lifecycle.owns(scope_id, identifier):
        raise PermissionError("Script cleanup requires its closing allocation scope")
    queue = get_directory_cleanup_store()
    record = store.get(identifier)
    if record:
        if (record.get("identity") or {}).get("resource_lifecycle_id") != scope_id:
            raise ValueError("Script run and test allocation have different scopes")
        service.cancel(identifier, record["caller_id"], lineage_id=record["lineage_id"])
        deliver_before_deletion(identifier)
        with store.domain().transaction() as connection:
            queue.lock(connection)
            row = store._read(connection, identifier, lock=True)
            if row and row["status"] not in service.TERMINAL:
                raise RuntimeError("Test ScriptRun has not stopped")
            connection.execute("DELETE FROM runs WHERE script_run_id=%s", (identifier,))
            enqueue_directory_cleanup(runtime.RUN_ROOT / identifier, owner_id=identifier,
                                      operation_id="test-end:"+identifier, actor="directory-retention",
                                      connection=connection)
    queue.advance_owner(identifier)
    if queue.status(owner_id=identifier, unfinished=True):
        raise RuntimeError("Script cleanup is still pending")
