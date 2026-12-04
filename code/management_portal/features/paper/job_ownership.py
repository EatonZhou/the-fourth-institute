"""Shared Paper job ownership through existing transactional/file adapters.

The database clock and the same transaction lock as job writes arbitrate leases.
Every worker write, including artifact publication, must hold fenced_write().
Deep Read keeps its existing default adapter and wire behavior. No new DDL.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import secrets
import threading
import time
import logging

from . import state_store as store

LEASE_SECONDS = 90
CONFIRMATION_SECONDS = 15 * 60
CLAIM_KEY = "_execution_lease"
_owner = ContextVar("paper_deep_read_owner", default=None)
LOGGER = logging.getLogger(__name__)


class OwnershipLost(RuntimeError):
    pass


class TableAdapter:
    """Adapter contract: shared lock+clock, normalized status/handoff, atomic merge.

    get/merge are called only inside locked(), and must use that transaction.
    The reserved execution envelope survives every business usage replacement.
    """
    def __init__(self, kind="deep_read_jobs"):
        self.kind = kind
        self.column = {"deep_read_jobs": "resident_handoff", "exp_jobs": "usage",
                       "review_jobs": "process_owner"}[kind]

    def locked(self, identity=None):
        if identity is None:
            return store.locked(self.kind)
        return store.mutation_lock(self.kind, identity)

    def get(self, identity):
        row = store.get(self.kind, identity)
        if row and self.column != "resident_handoff":
            row = {**row, "resident_handoff": dict((row.get(self.column) or {}).get("_job_execution") or {})}
        return row

    def merge(self, identity, patch):
        patch = dict(patch)
        if self.column != "resident_handoff":
            current = self.get(identity) or {}
            envelope = patch.pop("resident_handoff", current.get("resident_handoff") or {})
            patch[self.column] = {**dict(patch.get(self.column, current.get(self.column)) or {}),
                                  "_job_execution": envelope}
        return store.merge(self.kind, identity, patch)


def _job_lock(adapter, job_id):
    if isinstance(adapter, TableAdapter):
        return adapter.locked(job_id)
    return adapter.locked()  # File adapters carry the identity in their binding.


def current_identity():
    owner = _owner.get()
    if not owner:
        raise OwnershipLost("Task has no execution owner")
    return owner[0]


def metadata():
    owner = _owner.get()
    adapter = owner[2] if len(owner) > 2 else TableAdapter()
    return (adapter.get(owner[0]) or {}).get("resident_handoff") or {}


def checkpoint(key, value):
    worker_write(current_identity(), {"resident_handoff": {key: value}})


def stage_turn(stage, *, actor, on_receipt=None, **options):
    """Observe the same stage input; a durable intent forbids blind redelivery."""
    from .projection import turn, resume, input_receipt, confirm_input, InputConfirmationPending
    from ...society_service.workflow.lineage_workflows import WorkflowFailed, WorkflowPending
    record = dict(metadata().get("stages", {}).get(stage) or {})
    if not record and metadata().get("legacy_unconfirmed"):
        raise InputConfirmationPending("Legacy task has no confirmed stage locator; no input resubmitted")
    if record.get("result"):
        return record["result"]
    def save(**patch):
        nonlocal record
        record = {**record, **patch}
        checkpoint("stages", {**metadata().get("stages", {}), stage: record})
    def remember(handle):
        save(receipt=input_receipt(handle))
        if on_receipt:
            on_receipt(input_receipt(handle))
    receipt = record.get("receipt") or {}
    if record.get("intent"):
        if not receipt:
            raise InputConfirmationPending("Stage submission locator unavailable; no input resubmitted")
        receipt = confirm_input(actor=actor, receipt=receipt)
        remember(receipt)
        result = resume(actor=actor, resident_id=receipt["resident_id"], lineage_id=receipt["lineage_id"],
                        message_id=receipt["input_message_id"], receipt=receipt, on_submitted=remember)
    else:
        save(intent=True)
        try:
            result = turn(actor=actor, **options, on_assigned=remember, on_submitted=remember)
        except WorkflowFailed as exc:
            from .projection import receipt_from_resident_handle
            save(receipt=receipt_from_resident_handle(exc.handle))
            raise
        except WorkflowPending as exc:
            from .projection import receipt_from_resident_handle
            remember(receipt_from_resident_handle(exc.handle))
            raise
    if metadata().get("confirmation"):
        checkpoint("confirmation", {})
    save(result=result, phase="generated")
    return result


def confirmation_patch(exc, receipt):
    """Persist the first deadline across restarts; only observe the original request."""
    now = time.time()
    previous = receipt.get("confirmation") or {}
    deadline = previous.get("deadline", now + CONFIRMATION_SECONDS)
    if now >= deadline:
        return {"status": "error", "step": "error", "error": f"提交确认超时：{exc}"[:2000]}
    delay = min(120, previous.get("delay", 1) * 2)
    return {"status": "running", "step": "confirming submission", "error": "",
            "resident_handoff": {"confirmation": {"deadline": deadline, "delay": delay,
                                                   "next_at": min(deadline, now + delay)}}}


def settle_exception(exc):
    """A stable machine projection; render location belongs to the Paper UI."""
    from .projection import InputConfirmationPending
    from ...society_service.workflow.lineage_workflows import WorkflowPending
    if isinstance(exc, OwnershipLost):
        raise exc
    saved = metadata() if is_worker() else {}
    if any(saved.get(key) for key in ("validated_exp", "validated_review", "validated_explanation", "validated_image")):
        return {"status": "running", "step": "saving result", "error": str(exc)[:2000]}
    if isinstance(exc, (InputConfirmationPending, WorkflowPending, TimeoutError)):
        if isinstance(exc, TimeoutError) and any(
                stage.get("receipt", {}).get("input_message_id") and not stage.get("result")
                for stage in (saved.get("stages") or {}).values()):
            return {"status": "running", "step": "waiting for Resident", "error": ""}
        patch = confirmation_patch(exc, saved)
        schedule = patch.pop("resident_handoff", {})
        if schedule:
            checkpoint("confirmation", schedule["confirmation"])
        return patch
    return {"status": "error", "step": "error", "error": str(exc)[:2000]}


def public_state(job):
    """Add presentation keys, never render a page or expose cached private input."""
    if not job:
        return job
    result = {k: v for k, v in job.items() if k != "_job_execution"}
    for column in ("usage", "process_owner"):
        if isinstance(result.get(column), dict):
            result[column] = {k: v for k, v in result[column].items() if k != "_job_execution"}
    status, step = job.get("status"), job.get("step")
    result["can_retry"] = status == "error"
    result["status_label_key"] = ("正在确认任务状态" if status == "running" and step == "confirming submission" else
                                  "结果已生成，正在保存/核对" if status == "running" and step in {"saving result", "writing exp"} else
                                  "Task failed. See Details." if status == "error" else "")
    result["diagnostics"] = {"error": str(job.get("error") or ""), "step": step or ""}
    return result


def is_worker():
    return _owner.get() is not None


def _now(connection):
    return float(connection.execute("SELECT extract(epoch FROM clock_timestamp())").fetchone()[0])


def claim(job_id, adapter=None):
    adapter = adapter or TableAdapter()
    with _job_lock(adapter, job_id) as connection:
        job = adapter.get(job_id)
        if not job or job.get("status") not in {"queued", "running"}:
            return None
        handoff = dict(job.get("resident_handoff") or {})
        previous = handoff.get(CLAIM_KEY) or {}
        if adapter.kind != "deep_read_jobs" and not previous and job.get("status") == "running":
            handoff.setdefault("legacy_unconfirmed", True)
        now = _now(connection)
        if float(previous.get("expires_at") or 0) > now:
            return None
        lease = {"token": secrets.token_hex(16), "generation": int(previous.get("generation") or 0) + 1,
                 "expires_at": now + LEASE_SECONDS}
        adapter.merge(job_id, {"resident_handoff": {**handoff, CLAIM_KEY: lease}})
        return lease


@contextmanager
def fenced_write(job_id):
    """Lock, validate the live fence, and serialize its complete side effect.

    This also prevents a takeover during artifact publication. Administrative
    adoption/provenance routes remain explicit, outside worker ownership.
    """
    owner = _owner.get()
    if owner is None or owner[0] != job_id:
        raise OwnershipLost("Deep Read worker has no execution claim")
    adapter = owner[2] if len(owner) > 2 else TableAdapter()
    with _job_lock(adapter, job_id) as connection:
        job = adapter.get(job_id) or {}
        handoff = dict(job.get("resident_handoff") or {})
        lease = handoff.get(CLAIM_KEY) or {}
        if (lease.get("token") != owner[1]["token"] or float(lease.get("expires_at") or 0) <= _now(connection)
                or job.get("status") not in {"queued", "running"}):
            raise OwnershipLost("Deep Read execution claim expired or superseded")
        yield job


def worker_write(job_id, patch):
    """Merge a fenced patch while preserving the adapter's execution envelope."""
    owner = _owner.get()
    adapter = owner[2] if owner and len(owner) > 2 else TableAdapter()
    with fenced_write(job_id) as job:
        patch = dict(patch)
        if "resident_handoff" in patch:
            patch["resident_handoff"] = {**(job.get("resident_handoff") or {}), **patch["resident_handoff"]}
        return adapter.merge(job_id, patch)


def run(job_id, target, *, adapter=None):
    adapter = adapter or TableAdapter()
    lease = claim(job_id, adapter)
    if lease is None:
        return False
    stop = threading.Event()
    token = _owner.set((job_id, lease, adapter))

    def heartbeat():
        context = _owner.set((job_id, lease, adapter))
        try:
            while not stop.wait(LEASE_SECONDS / 3):
                try:
                    with fenced_write(job_id) as job:
                        handoff = dict(job.get("resident_handoff") or {})
                        with _job_lock(adapter, job_id) as connection:
                            handoff[CLAIM_KEY] = {**lease, "expires_at": _now(connection) + LEASE_SECONDS}
                            adapter.merge(job_id, {"resident_handoff": handoff})
                except Exception as exc:
                    # An expired/unreachable claim is never revived. The worker
                    # will fail its next write; a new owner observes the input.
                    LOGGER.warning('Paper job heartbeat stopped: job=%s error_type=%s',
                                   job_id, type(exc).__name__)
                    return
        finally:
            _owner.reset(context)

    thread = threading.Thread(target=heartbeat, name="paper-job-lease", daemon=True)
    thread.start()
    try:
        target(job_id)
    except OwnershipLost:
        pass
    finally:
        stop.set()
        thread.join(timeout=2)
        try:
            with fenced_write(job_id) as job:
                handoff = dict(job.get("resident_handoff") or {})
                handoff[CLAIM_KEY] = {**lease, "expires_at": 0}
                adapter.merge(job_id, {"resident_handoff": handoff})
        except OwnershipLost:
            pass
        finally:
            _owner.reset(token)
    return True


def run_task(job_id, payload, *, adapter, target):
    job = adapter.get(job_id)
    if not job or job.get("status") not in {"queued", "running"}:
        return None
    if isinstance(adapter, TableAdapter) and not job.get("created_by"):
        expire_task(job_id, payload, "Missing Paper job principal", adapter=adapter)
        return None
    handoff = job.get("resident_handoff") or {}
    delay = float((handoff.get("confirmation") or {}).get("next_at") or 0) - time.time()
    if delay > 0:
        return delay
    run(job_id, target, adapter=adapter)
    current = adapter.get(job_id) or {}
    return 30 if current.get("status") in {"queued", "running"} else None


def expire_task(job_id, payload, reason, *, adapter):
    with _job_lock(adapter, job_id):
        job = adapter.get(job_id)
        if job and job.get("status") in {"queued", "running"}:
            adapter.merge(job_id, {"status": "error", "step": "error", "error": str(reason),
                                   "updated_at": time.time()})
    if adapter.kind in {"deep_read_jobs", "exp_jobs"} and job and job.get("paper_id"):
        from .reading_jobs import _publish_run_record
        _publish_run_record(adapter.kind, job["paper_id"], job_id)
