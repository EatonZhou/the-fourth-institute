"""Reserve the next Provider turn while the Resident still owns the admitted input."""
from datetime import datetime
import time

from management_portal.execution.contracts import ExecutionRequest
from ..domain_ports import execution_port
from . import domain_common, execution_work, record_domain, recovery_status, recovery_tasks, restart_handoff


def wait_until_ready(request, facts, ended_at, check_current, process_wait_start):
    process_deadline = None
    while check_current():
        result = execution_port.continuation_readiness(
            request.provider, request.session.backend_route_id, facts, ended_at,
            process_only=process_deadline is not None,
        )
        if result["state"] == "ready":
            return check_current()
        if result["state"] == "expired":
            return False
        pause = result["delay"]
        if result["state"] == "waiting_process":
            if process_deadline is None:
                process_deadline = process_wait_start() + result["timeout"]
            pause = min(pause, process_deadline - time.time())
        if pause <= 0 or not _pause(pause, check_current):
            return False
    return False


def _pause(seconds, check_current):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        time.sleep(min(0.5, max(0, until - time.monotonic())))
        if not check_current():
            return False
    return True


def _reserve_bad_request_attempt(record, message_id, request):
    """Spend the per-input budget in the transaction reserving the successor."""
    entry = recovery_status.recovery_entry(record, message_id)
    attempts = int(entry.get("attempts") or 0)
    if (record.get("intake_open") is False or entry.get("disabled") or entry.get("bad_request_continued")
            or attempts >= recovery_status.MAX_RECOVERY_ATTEMPTS
            or request.metadata.get("user_message_id") != message_id):
        return False
    recovery_tasks.update(record, message_id, {
        "attempts": attempts + 1, "bad_request_continued": True,
        "recovered_at": domain_common.now_iso(), "recovered_by": record["resident_id"],
    })
    return True


def advance(resident_id, continuation_id, claimed_job, failure):
    if failure.error_code != "provider_turn_ended" or not claimed_job.get("user_message_id"):
        return False
    predecessor = claimed_job["execution_id"]

    def check_current():
        control = execution_work.read_control(resident_id)["state"]
        if control.get("execution_id") != predecessor or not execution_work.matches_continuation(control, continuation_id):
            raise restart_handoff.ExecutionHandedOff()
        if control.get("stop_requested_at"):
            raise domain_common.ResidentTurnCancelled("Resident stopped between Provider turns", usage=failure.usage)
        return True

    with record_domain.state_lock(resident_id):
        record = record_domain.find_resident(resident_id)
        if not record:
            raise restart_handoff.ExecutionHandedOff()
        check_current()
        job = execution_work.read(record)
        request = execution_port.successor_request(ExecutionRequest.from_payload(job["execution_request"]), failure.error_details)
        if request is None:
            return False
        if failure.finished_at:
            ended_at = datetime.fromisoformat(failure.finished_at.replace("Z", "+00:00")).timestamp()
        else:
            if "continuation_wait_started_at" not in job:
                job["continuation_wait_started_at"] = time.time()
                execution_work.write(record, job)
            ended_at = job["continuation_wait_started_at"]

    def process_wait_start():
        with record_domain.state_lock(resident_id):
            check_current()
            job = execution_work.read(record)
            if "continuation_process_wait_at" not in job:
                job["continuation_process_wait_at"] = time.time()
                execution_work.write(record, job)
            return job["continuation_process_wait_at"]

    if not wait_until_ready(request, failure.error_details, ended_at, check_current, process_wait_start):
        return False
    with record_domain.state_lock(resident_id):
        check_current()
        job = execution_work.read(record)
        if failure.error_details.get("reason") == "antigravity_bad_request":
            record = record_domain.find_resident(resident_id)
            if not record or not _reserve_bad_request_attempt(record, job["user_message_id"], request):
                return False
        for field in ("submitted_at", "execution_terminal_status", "execution_event_cursor", "execution_acknowledged",
                      "retry_of_execution_id", "dispatched_at", "continuation_process_wait_at", "continuation_wait_started_at"):
            job.pop(field, None)
        job.update(execution_id=request.execution_id, execution_request=request.to_payload(),
                   execution_continuation=request.metadata["execution_continuation"])
        execution_work.write(record, job)
    return True
