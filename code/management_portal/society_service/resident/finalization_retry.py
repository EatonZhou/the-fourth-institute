"""Retry a failed Resident finalizer on its original execution, without rerunning the turn."""
from __future__ import annotations

import hashlib
import logging
from time import time

import psutil

from management_common.backoff import delay_at
from management_common.location_records import located_record

from . import delivery_storage, execution_storage
from .. import lifecycle
from ..state_store import get_lineage_data_store


MAX_IDENTICAL_FAILURES = 5
# Both Dev and Release may recover the same Job. Only a process started after
# the circuit opened may begin a fresh round, irrespective of which one wrote it.
PROCESS_STARTED_AT = psutil.Process().create_time()
LOGGER = logging.getLogger(__name__)


def retry_wait(job):
    """Return seconds remaining, or None for a circuit open in this process."""
    retry = job.get("finalization_retry") or {}
    if retry.get("opened_at"):
        return 0 if PROCESS_STARTED_AT > retry["opened_at"] else None
    return max(0, retry.get("retry_at", 0) - time())


def record_failure(resident_id, job, exc, action, **details):
    """Update just this execution's retry receipt; publication uses the existing outbox."""
    error = f"{type(exc).__name__}: {exc}"

    def write(connection):
        # Serialize with general Job replacement, which locks the Resident
        # before reading progress and merging it into the next revision.
        connection.execute("SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE", (resident_id,))
        row = connection.execute(
            "SELECT progress_json FROM resident_execution_work WHERE resident_id=%s "
            "AND execution_id=%s AND input_message_id=%s AND progress_json->>'continuation_id'=%s FOR UPDATE",
            (resident_id, job.get("execution_id"), job.get("user_message_id") or "", job.get("continuation_id")),
        ).fetchone()
        if not row:
            return None
        progress = located_record(row["progress_json"])
        if progress.get("finished_at") or progress.get("outcome") in execution_storage.TERMINAL:
            return None
        prior = progress.get("finalization_retry") or {}
        if prior.get("opened_at"):
            if retry_wait(progress) is None:
                return None
            prior = {}
        fingerprint = hashlib.sha256(error.encode("utf-8", errors="replace")).hexdigest()
        traced = list(prior.get("traced_errors", []))
        trace = fingerprint not in traced and len(traced) < 200
        if trace:
            traced.append(fingerprint)
        attempts = prior.get("attempts", 0) + 1
        consecutive = prior["consecutive"] + 1 if prior.get("error") == error else 1
        now = time()
        retry = dict(action=action, details=details, error=error, attempts=attempts, consecutive=consecutive)
        retry["traced_errors"] = traced
        if consecutive >= MAX_IDENTICAL_FAILURES:
            retry["opened_at"] = now
        else:
            retry["retry_at"] = now + delay_at(5, 300, attempts - 1)
        revision = connection.execute(
            "UPDATE resident_execution_work SET progress_json=jsonb_set(progress_json,'{finalization_retry}',%s::jsonb), "
            "revision=nextval('resident_execution_revision') WHERE resident_id=%s RETURNING revision",
            (execution_storage.encode(retry), resident_id),
        ).fetchone()["revision"]
        if retry.get("opened_at") or progress.get("finalization_retry", {}).get("opened_at"):
            delivery_storage.enqueue_state(connection, resident_id, revision)
        return retry, trace

    recorded = get_lineage_data_store().database.write(write)
    if recorded:
        retry, trace = recorded
        LOGGER.error("Resident %s execution %s finalization failed (attempt %d, consecutive %d%s): %s",
                     resident_id, job.get("execution_id"), retry["attempts"], retry["consecutive"],
                     ", retries stopped" if retry.get("opened_at") else "", " ".join(error.splitlines()),
                     exc_info=exc if trace else None)
        if retry.get("opened_at"):
            lifecycle.notify_execution_binding(resident_id)
    else:
        LOGGER.warning("Resident %s execution %s finalization failed after its binding changed: %s",
                       resident_id, job.get("execution_id"), " ".join(error.splitlines()))
