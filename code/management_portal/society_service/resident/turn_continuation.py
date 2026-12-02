"""Reserve the next Provider turn while the Resident still owns the admitted input."""
from dataclasses import replace
from datetime import datetime
import hashlib
import time

from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.harness.capabilities import ERROR_CONTINUATION
from management_portal.execution.harness.core import ProviderErrorRecoveryPolicy
from management_portal.execution.harness.settings import normalize_agent_harness_settings
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.execution.providers.egress import egress_state
from management_portal.execution.providers.continuation import (
    PROVIDER_CONTINUATION_WAIT_SECONDS, EGRESS_BLOCK_CONTINUE_ATTEMPTS,
    EGRESS_BLOCK_WAIT_SECONDS, EGRESS_PROBE_INTERVAL_SECONDS,
)
from . import domain_common, execution_work, record_domain, restart_handoff


def successor_request(request, facts):
    reason = facts.get("reason")
    if (facts.get("can_continue") is not True or type(facts.get("input_received")) is not bool
            or request.operation != "turn" or not request.session.binding_id
            or (request.runtime_options.get("execution_constraints") or {}).get("text_only")):
        return None
    definition = AGENT_PROVIDERS[request.provider]
    previous = request.runtime_options.get("execution_continuation") or {}
    counts = dict(previous.get("counts") or {})
    successor = facts.get("successor_turn_id") or ""
    if successor:
        if not definition.provider_starts_successor or successor == previous.get("successor_turn_id"):
            return None
    else:
        if ERROR_CONTINUATION not in definition.harness_capabilities(request.session.backend_route_id):
            return None
        if reason in {"provider_system_error", "egress_blocked", "egress_unreachable"}:
            settings = normalize_agent_harness_settings(request.runtime_options.get("agent_harness"))
            if not settings["features"]["provider_error_continue"]["enabled"]:
                return None
        if reason in {"egress_blocked", "egress_unreachable"}:
            key, limit = "egress", EGRESS_BLOCK_CONTINUE_ATTEMPTS
        elif reason == "provider_system_error":
            key, limit = "provider_error", ProviderErrorRecoveryPolicy().max_continue_attempts
        elif reason == "remote_compact_overflow":
            key, limit = "compact_overflow", 1
        elif reason in {"missing_final_response", "turn_interrupted", "worker_handover"}:
            key, limit = "interrupted", 2
        else:
            return None
        if counts.get(key, 0) >= limit:
            return None
        counts[key] = counts.get(key, 0) + 1
    continuation = {**facts, "predecessor_execution_id": request.execution_id,
                    "successor_turn_id": successor, "counts": counts}
    identity = "execution-" + hashlib.sha256(("provider-turn:" + request.execution_id).encode()).hexdigest()[:24]
    options = {**request.runtime_options, "execution_id": identity, "execution_continuation": continuation}
    metadata = {**request.metadata, "execution_id": identity, "execution_continuation": continuation}
    metadata.pop(definition.session_reset_key, None)
    received = facts["input_received"]
    if received or successor:
        for name in ("input_variants", "fork_context_input", "resident_carried_infos"):
            metadata.pop(name, None)
    return replace(request, execution_id=identity, correlation_id=identity, runtime_options=options,
                   metadata=metadata, prompt="continue" if received else request.prompt,
                   input_media=() if received or successor else request.input_media).validate()


def wait_until_ready(facts, ended_at, check_current, process_ready=None, process_wait_start=time.time):
    """Use the terminal timestamp so a reconnect cannot restart the waiting budget."""
    upstream = facts.get("upstream") if facts["reason"] in {"egress_blocked", "egress_unreachable"} else ""
    delay = ProviderErrorRecoveryPolicy().continue_delay_seconds if facts["reason"] == "provider_system_error" else 0
    deadline = ended_at + (EGRESS_BLOCK_WAIT_SECONDS if upstream else delay)
    while check_current():
        now = time.time()
        if upstream:
            if egress_state(upstream) == "allowed":
                break
            pause = min(EGRESS_PROBE_INTERVAL_SECONDS, deadline - now)
        else:
            if now >= deadline:
                break
            pause = deadline - now
        if pause <= 0 or not _pause(pause, check_current):
            return False
    else:
        return False

    if not check_current():
        return False
    if process_ready is None:
        return True
    deadline = None
    while not process_ready():
        if deadline is None:
            deadline = process_wait_start() + PROVIDER_CONTINUATION_WAIT_SECONDS
        pause = min(5, deadline - time.time())
        if pause <= 0 or not _pause(pause, check_current):
            return False
    return check_current()


def _pause(seconds, check_current):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        time.sleep(min(0.5, max(0, until - time.monotonic())))
        if not check_current():
            return False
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
        request = successor_request(ExecutionRequest.from_payload(job["execution_request"]), failure.error_details)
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

    probe = AGENT_PROVIDERS[request.provider].runtime_adapter().continuation_process_ready

    def process_ready():
        return probe(request.session.backend_route_id)

    if not wait_until_ready(failure.error_details, ended_at, check_current, process_ready, process_wait_start):
        return False
    with record_domain.state_lock(resident_id):
        check_current()
        job = execution_work.read(record)
        for field in ("submitted_at", "execution_terminal_status", "execution_event_cursor", "execution_acknowledged",
                      "retry_of_execution_id", "dispatched_at", "continuation_process_wait_at", "continuation_wait_started_at"):
            job.pop(field, None)
        job.update(execution_id=request.execution_id, execution_request=request.to_payload(),
                   execution_continuation=request.metadata["execution_continuation"])
        execution_work.write(record, job)
    return True
