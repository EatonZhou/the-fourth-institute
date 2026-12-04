"""Resident domain responsibilities: execution."""
from __future__ import annotations


from .input_constraints import fresh_text_constraints
from management_common.terminal_status import canonical_status_spelling
from management_portal.execution.accounts.selection_contract import QUOTA_SETTINGS

import logging
import secrets
from copy import deepcopy

from .. import invariant_locks
from . import restart_handoff as resident_restart_handoff


from ..errors import LineageConflictError

from . import backend as resident_backend, catalog as resident_catalog, conversation_stream as resident_conversation_stream, execution_provider as resident_execution_provider, held_infos as resident_held_infos, input_scope as resident_input_scope, execution_work as resident_execution_work, lineage as resident_lineage, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain, execution_engine_domain as resident_execution_engine_domain, lifecycle_domain as resident_lifecycle_domain, prompt_domain as resident_prompt_domain, runtime_domain as resident_runtime_domain, session_backend_domain as resident_session_backend_domain
from ..domain_ports import execution_port, resident_domain_port, resident_terminal_port
from .access import manage_refusal
from .default_backend import AccountChoiceRequired, configuration
from management_portal.execution.accounts.accounts import DefaultAccountUnavailable
from .fork_context import initial_context_compaction_completed as _initial_context_compaction_completed, requires_initial_context_compaction as _requires_initial_context_compaction
from .runtime_payload import runtime_settings_updates_from_payload as _runtime_settings_updates_from_payload
from dataclasses import dataclass, field, replace
from management_common.actor_identity import canonical_actor_id
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from typing import Any, Callable, Mapping
import copy
from management_portal.execution.resident import runtime_settings as resident_runtime_settings
import sys
from contextlib import contextmanager

from . import finalization_retry
from . import domain_common as resident_domain_common


def read_resident_runtime_settings(
    resident_id: str,
    actor: str = "",
) -> dict[str, Any]:
    from . import access as resident_access
    from management_portal.execution.resident.capability_settings import settings_application
    with resident_record_domain.state_lock(resident_id), resident_lineage.access_snapshot_scope():
        target = resident_record_domain.resolve_resident_runtime_target(
            resident_id,
            actor,
            require_visible=True,
        )
        record = target.record
        actor_id = canonical_actor_id(actor)
        owner = resident_access.has_resident_workspace_authority(
            record,
            actor_id,
        )
        if not owner:
            raise PermissionError("无权读取该 Resident 的 runtime 设置")
        runtime_settings = resident_runtime_domain.read_resident_runtime_settings(record)
        default_runtime_settings = dict(runtime_settings)
        quota_switch = resident_domain_port.quota_switch_state(record)
        revision = resident_runtime_domain.resident_settings_revision(record, runtime_settings)
        return {
            "resident_id": target.resident_id,
            "runtime_settings": runtime_settings,
            "backend": record["backend"],
            "default_runtime_settings": default_runtime_settings,
            "settings_revision": revision,
            "quota_switch": quota_switch,
            "application": settings_application(
                runtime_settings, backend=str(record.get("backend") or ""), revision=revision,
            ),
        }


def settings_router_id(record: dict) -> str:
    from ..family import familize as family_familize; from ..lineage import aggregate as lineage_aggregate

    lineage = lineage_aggregate.read_lineage_state(record["lineage_id"])
    return family_familize.router_of_facade(lineage, record["resident_id"])


def require_runtime_settings_target(record: dict) -> None:
    from management_portal.hatg.contracts import invalid
    from ..family import facade as family_facade

    if family_facade.is_facade(record):
        router = settings_router_id(record)
        message = ("请用 Family Router 的 ID 修改运行设置" if router
                   else "该 Family 门面没有登记运行设置的 Router")
        raise invalid(message, runtime_settings_resident_id=router)


def _require_runtime_settings_writer(record: dict, actor: str) -> None:
    from management_portal import permission_system
    from . import access as resident_access

    if (not resident_access.can_manage_resident(record, actor, operation="UpdateResidentSettings")
            or not permission_system.allows(actor, "UpdateResidentSettings", {"resident_id": record["resident_id"]})):
        raise manage_refusal(record)
    require_runtime_settings_target(record)
    if not resident_access.has_resident_workspace_authority(record, actor):
        raise manage_refusal(record)


def prepare_resident_runtime_settings_change(resident_id: str, actor: str = "", payload: object = None) -> Callable[[], dict]:
    """Validate outside the mutation lock and reauthorize at the CAS commit."""
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后修改 runtime 设置")
    if not isinstance(payload, dict):
        raise ValueError("runtime settings payload must be an object")
    data = dict(payload)
    expected_revision = data.pop("expected_revision", None)
    if "expected_revision" in payload and (not isinstance(expected_revision, str) or not expected_revision):
        raise ValueError("expected_revision must be a nonempty settings revision")
    if "runtime_settings" in data:
        if set(data) != {"runtime_settings"} or not isinstance(data["runtime_settings"], dict):
            raise ValueError("runtime_settings envelope must contain an object and no extra fields")
        raw_changes = dict(data["runtime_settings"])
    else:
        raw_changes = data
    if "reporting" in raw_changes:
        raise ValueError("UpdateResidentReporting 修改汇报设置")
    requested_route = raw_changes.pop("backend_route_id", None)
    if requested_route is not None and (not isinstance(requested_route, str) or not requested_route.strip()):
        raise ValueError("backend_route_id must name an enabled Model API account")
    requested_updates = _runtime_settings_updates_from_payload(
        raw_changes,
        include_blank=True,
    )
    if not requested_updates and requested_route is None:
        raise ValueError("runtime_settings required")

    with resident_record_domain.state_lock(resident_id):
        target = resident_record_domain.resolve_resident_runtime_target(
            resident_id,
            actor_id,
            require_visible=True,
        )
        record = target.record
        _require_runtime_settings_writer(record, actor_id)
        validation_record = copy.deepcopy(record)
        validation_current = resident_runtime_domain.read_resident_runtime_settings(record)
        if expected_revision is not None and expected_revision != resident_runtime_domain.resident_settings_revision(record, validation_current):
            raise LineageConflictError("Resident settings revision changed; read current settings before saving",
                                       resource="resident_runtime_settings")
        validation_key = runtime_settings_validation_key(record)

    # Provider catalogs come from ExecutionService and can perform I/O.
    # Keep that read outside the Resident invariant lock, then commit only
    # if both the selected Provider route and settings still match.
    validation_updates = dict(requested_updates)
    if requested_route is not None:
        if resident_backend.execution_backend(validation_record) != "provider_api":
            raise ValueError("backend_route_id settings are only supported by Model API")
        validation_record["backend_route_id"] = requested_route.strip()
        validation_updates.setdefault("model", validation_current.get("model", ""))
    validated_updates = resident_runtime_domain.validate_backend_runtime_updates(
        validation_record,
        validation_current,
        validation_updates,
    )

    def commit() -> dict:
        with resident_record_domain.state_lock(resident_id):
            target = resident_record_domain.resolve_resident_runtime_target(
                resident_id,
                actor_id,
                require_visible=True,
            )
            record = target.record
            _require_runtime_settings_writer(record, actor_id)
            current = resident_runtime_domain.read_resident_runtime_settings(record)
            if expected_revision is not None and expected_revision != resident_runtime_domain.resident_settings_revision(record, current):
                raise LineageConflictError("Resident settings revision changed during Provider validation",
                                           resource="resident_runtime_settings")
            if (
                current != validation_current
                or runtime_settings_validation_key(record) != validation_key
            ):
                raise LineageConflictError("Resident runtime settings changed during Provider validation",
                                           resource="resident_runtime_settings")

            now = resident_domain_common.now_iso()
            next_settings = resident_runtime_settings.merge_settings(
                current,
                validated_updates, backend=record["backend"],
                actor=actor_id,
                updated_at=now,
            )
            next_settings = resident_runtime_settings.mark_portal_manual_authority(
                next_settings, backend=record["backend"],
                actor=actor_id,
                updated_at=now,
            )
            changed_settings = {
                key: next_settings.get(key)
                for key in validated_updates
                if current.get(key) != next_settings.get(key)
            }
            route_changed = requested_route is not None and requested_route.strip() != str(record.get("backend_route_id") or "")
            if route_changed:
                changed_settings["backend_route_id"] = requested_route.strip()
            if not changed_settings:
                result = read_resident_runtime_settings(target.resident_id, actor_id)
                result["active_turn_settings_update"] = {"requested": False, "status": "unchanged"}
                result["active_turn_fields"] = []
                result["next_turn_fields"] = []
                return result
            next_turn_fields = sorted(changed_settings)
            def commit_settings():
                if route_changed:
                    record["backend_route_id"] = requested_route.strip()
                resident_runtime_domain.write_resident_runtime_settings(record, next_settings)
                record["updated_at"] = now
                if route_changed:
                    resident_record_domain.save_resident_record(record, commit_configuration=True)
                else:
                    resident_record_domain.save_resident_record(record)
            resident_catalog.get_catalog().state_store.transaction(commit_settings)
            # An admitted turn retains its snapshot. Explicit live controls use
            # their own operations; saving settings only configures later input.
            active_turn_settings_update = {"requested": False, "status": "next_turn"}
            result = read_resident_runtime_settings(target.resident_id, actor_id)
            result["active_turn_settings_update"] = active_turn_settings_update
            result["active_turn_fields"] = []
            result["next_turn_fields"] = [
                name for name in next_turn_fields
                if name not in result["active_turn_fields"] and name not in {*QUOTA_SETTINGS, "allow_request_permission"}
            ]
            return result

    return commit


def change_resident_runtime_settings(resident_id: str, actor: str = "", payload: object = None) -> dict:
    for attempt in range(3):
        prepared = prepare_resident_runtime_settings_change(resident_id, actor, payload)
        try:
            return prepared()
        except LineageConflictError:
            if attempt == 2 or (isinstance(payload, dict) and "expected_revision" in payload):
                raise
    raise AssertionError("unreachable")


def _lineage_terminal_fact_fields(job: dict[str, Any]) -> dict[str, str]:
    return {
        "lineage_id": str(job.get("lineage_id") or "").strip(),
        "business_ref": str(job.get("business_ref") or "").strip()[:500],
    }


def _notify_lineage_message_completed(
    resident_id: str,
    actor: str,
    message_id: str,
    *,
    completed_at: str = "",
    lineage_id: str = "",
    business_ref: str = "",
) -> None:
    """Queue one durable completion fact after the Conversation commit."""
    if str(message_id or "").strip():
        from ..lineage import program_resident_inputs as lineage_program_resident_inputs
        lineage_program_resident_inputs.cleanup_delivery_profiles(lineage_id=lineage_id, message_id=message_id)
    if not str(actor or "").strip() or not str(message_id or "").strip():
        return
    resident_terminal_port.report(
        resident_id,
        actor,
        message_id,
        completed_at=completed_at,
        lineage_id=lineage_id,
        business_ref=business_ref,
    )


def _notify_lineage_message_terminal(
    resident_id: str,
    actor: str,
    message_id: str,
    *,
    terminal_status: str,
    completed_at: str = "",
    lineage_id: str = "",
    business_ref: str = "",
) -> None:
    """Notify Lineage after a non-success Resident terminal is durable."""

    status = canonical_status_spelling(str(terminal_status or "").strip().lower())
    if status == "completed":
        _notify_lineage_message_completed(
            resident_id,
            actor,
            message_id,
            completed_at=completed_at,
            lineage_id=lineage_id,
            business_ref=business_ref,
        )
        return
    if status in {"failed", "cancelled"} and str(message_id or "").strip():
        from ..lineage import program_resident_inputs as lineage_program_resident_inputs
        lineage_program_resident_inputs.cleanup_delivery_profiles(lineage_id=lineage_id, message_id=message_id)
    if (
        status not in {"failed", "cancelled"}
        or not str(actor or "").strip()
        or not str(message_id or "").strip()
    ):
        return

    resident_terminal_port.report(
        resident_id,
        actor,
        message_id,
        completed_at=completed_at,
        terminal_status=status,
        lineage_id=lineage_id,
        business_ref=business_ref,
    )


def _lineage_notifiable_execution(job: dict[str, Any]) -> bool:
    """Exclude compact/create lifecycle jobs from work-turn terminal facts."""

    return bool(str(job.get("execution_id") or "").strip()) and str(
        job.get("operation") or ""
    ) not in {
        "backend_compact",
        "context_fork_create",
    }


def _completion_applied(job: dict[str, Any]) -> bool:
    return resident_execution_work.completion_applied(job)


def _mark_completion_applied(job: dict[str, Any], timestamp: str) -> None:
    job["completion_applied_at"] = str(timestamp or resident_domain_common.now_iso())
    job["completion_applied_execution_id"] = resident_execution_work.submitted_execution_id(job)


def _finalize_applied_execution(
    resident_id: str,
    continuation_id: str,
    current_job: dict[str, Any],
) -> bool:
    """Ack one already-applied result and return whether its queue advanced."""

    if not resident_input_queue_domain.reconcile_queued_turn_inputs(
        resident_id, str(current_job.get("execution_id") or ""), turn_finished=True,
    ):
        return False
    if not resident_input_queue_domain.acknowledge_execution(current_job):
        return False
    record = resident_record_domain.find_resident(resident_id) or {}
    if not record:
        return False
    if current_job.get('operation') == 'context_fork_create':
        from .initialization_credits import finish
        if not finish(record, current_job):
            return False
    session_state = resident_record_domain.record_backend_session_state(record)
    with resident_record_domain.state_lock(resident_id):
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(job, continuation_id):
            return False
        if str(job.get("execution_id") or "") != str(current_job.get("execution_id") or ""):
            # Promotion keeps the continuation; a second finalizer of the same
            # completion must not clear the job another runner already advanced.
            return False
        now = resident_domain_common.now_iso()
        queue = resident_execution_work.waiting_input_queue(job)
        if queue:
            next_job = resident_execution_work.pop_next_waiting(queue)
            resident_execution_work.promote_queue_item(
                job,
                next_job,
                queue,
                now,
                retain_continuation=True,
            )
            record["session_state"] = session_state
            resident_execution_work.write(record, job)
            resident_record_domain.save_resident_record(record)
            return True
        resident_execution_work.clear(record)
        return False


def apply_cancelled_continuation(
    resident_id: str,
    continuation_id: str,
    *,
    usage: Mapping[str, Any] | None = None,
) -> bool:
    """Persist a confirmed cancellation before advancing the Resident queue."""

    # Workspace/session reads and Conversation IO are outside the Resident
    # command lock. A confirmed old result must never settle its replacement.
    record = resident_record_domain.find_resident(resident_id) or {}
    if not record:
        return False
    repository = resident_conversation_stream.get_repository()
    terminal_job: dict[str, Any] = {}
    with resident_record_domain.state_lock(resident_id):
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(job, continuation_id):
            return False
        # A retry after a failed publication shows the notice the first attempt
        # authorized: the notice's identity covers its content and its time.
        authorized_notice = resident_execution_work.authorized_projection(
            job, execution_id=str(job.get("execution_id") or ""),
            message_id=resident_input_queue_domain.resident_execution_stopped_message_id(job),
        )
        now = str(
            job.get("stop_requested_at")
            or (authorized_notice or {}).get("created_at")
            or resident_domain_common.now_iso()
        )
        job.update({
            "error": "",
            "execution_terminal_status": "cancelled",
            "stopped_by": str(job.get("stop_requested_by") or ""),
            "stopped_at": now,
            "updated_at": now,
        })
        job.pop("runtime_error", None)
        user_message_id = str(job.get("user_message_id") or "")
        expected_execution_id = str(job.get("execution_id") or "")
        terminal_fields = {key: job[key] for key in (
            "error", "execution_terminal_status", "stopped_by", "stopped_at", "updated_at",
        )}
    def same_execution_input(current):
        return (str(current.get("execution_id") or "") == expected_execution_id
                and str(current.get("user_message_id") or "") == user_message_id)
    started = not user_message_id or repository.agent_data.chat_message(resident_id, user_message_id) is not None
    if started:
        notice = authorized_notice or resident_input_queue_domain.resident_execution_stopped_event(
            # Submission identity is not evidence of a Stop request. Provider
            # or infrastructure cancellation may have no recorded operator.
            str(job.get("stopped_by") or ""), job,
            queue_continues=bool(resident_execution_work.waiting_input_queue(job)),
            backend_label=resident_backend.backend_label(record),
        )
        with resident_record_domain.state_lock(resident_id):
            current = resident_execution_engine_domain.read_resident_execution_control(resident_id)
            if not same_execution_input(current):
                return False
            if not resident_execution_work.authorize_conversation_projection(
                record, execution_id=expected_execution_id, message=notice, terminal_notice=True,
            ):
                return False
        resident_lifecycle_domain.append_conversation_message(resident_id, notice, terminal_notice=True)
    # The input fact refers to this exact completed execution. Its terminal
    # event precedes idle/queue promotion; retries reuse the stable stop notice.
    with resident_record_domain.state_lock(resident_id):
        current = resident_execution_engine_domain.read_resident_execution_control(resident_id)
        if not same_execution_input(current):
            return False
    if user_message_id:
        repository.set_input_state(resident_id, user_message_id, "cancelled", updated_at=now)
    # Bindings may have changed during projection. Resolve before taking the
    # short merge scope, then re-read the Job to preserve new queue arrivals.
    record = resident_record_domain.find_resident(resident_id) or {}
    if not record:
        return False
    session_state = "active" if resident_backend.record_session_id(record) else str(record.get("session_state") or "")
    with resident_record_domain.state_lock(resident_id):
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(job, continuation_id) or not same_execution_input(job):
            return False
        if started:
            resident_execution_work.complete_conversation_projection(
                record, execution_id=expected_execution_id, message_id=notice["message_id"],
            )
            job = resident_execution_work.read(record)
        job.update(terminal_fields)
        job.pop("runtime_error", None)
        _mark_completion_applied(job, now)
        record["session_state"] = session_state
        record["last_error"] = ""
        record.pop("last_runtime_error", None)
        if usage:
            record["last_turn_usage"] = dict(usage)
            record["last_turn_usage_at"] = now
        resident_execution_work.write(record, job)
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
        terminal_job = {
            **job,
            "outcome": "cancelled",
            "finished_at": now,
        }

    if _lineage_notifiable_execution(terminal_job):
        _notify_lineage_message_terminal(
            resident_id,
            str(terminal_job.get("actor") or ""),
            str(terminal_job.get("user_message_id") or ""),
            terminal_status="cancelled",
            completed_at=str(terminal_job.get("finished_at") or ""),
            **_lineage_terminal_fact_fields(terminal_job),
        )
    return _finalize_applied_execution(
        resident_id,
        continuation_id,
        terminal_job,
    )


def run_resident_execution(resident_id: str, continuation_id: str) -> None:
    with resident_state_scope(resident_id, "resident.job"):
        _run_resident_execution_scoped(resident_id, continuation_id)


@dataclass
class _ContinuationJob:
    """The Job a continuation works on and its Resident, as last read under the Resident lock.

    A failure is recorded against this Job; a delivery that submitted a new
    Execution through its own job copy rebinds it.
    """

    record: dict[str, Any] = field(default_factory=dict)
    job: dict[str, Any] = field(default_factory=dict)
    completed_record: dict[str, Any] = field(default_factory=dict)


def _run_resident_execution_scoped(resident_id: str, continuation_id: str) -> None:
    """Run the Resident's Jobs one after another while each finished Job advances the queue."""

    terminal_applied_job: dict[str, Any] = {}
    try:
        while True:
            claimed = _ContinuationJob()
            try:
                if not _claim_job(resident_id, continuation_id, claimed):
                    return
                retry = claimed.job.get("finalization_retry") or {}
                details = retry.get("details") or {}
                if retry.get("action") == "cancelled":
                    raise resident_domain_common.ResidentTurnCancelled("Retry confirmed cancellation", usage=details.get("usage"))
                if retry.get("action") == "failed":
                    raise resident_domain_common.ResidentExecutionFailed(details, details["error"], usage=details.get("usage"))
                try:
                    if not _run_claimed_job(resident_id, continuation_id, claimed):
                        return
                except resident_domain_common.ResidentExecutionFailed as failure:
                    from .turn_continuation import advance
                    if not advance(resident_id, continuation_id, claimed.job, failure):
                        raise
            except resident_restart_handoff.ExecutionHandedOff:
                return
            except resident_domain_common.ResidentTurnCancelled as exc:
                try:
                    if apply_cancelled_continuation(resident_id, continuation_id, usage=exc.usage):
                        continue
                except Exception as error:
                    finalization_retry.record_failure(resident_id, claimed.job, error, "cancelled", usage=exc.usage)
                return
            except Exception as exc:
                from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable

                from psycopg.errors import LockNotAvailable

                if isinstance(exc, (ExecutionServiceUnavailable, ExecutionResponseUnknown, LockNotAvailable)) and claimed.job.get("execution_id"):
                    # A transient lock or transport failure can occur on either side
                    # of submit. Wake the same reserved execution for an
                    # idempotent submit or observation of the existing turn.
                    logging.getLogger(__name__).warning(
                        "Resident %s observation deferred for Execution %s: %s",
                        resident_id, claimed.job["execution_id"], type(exc).__name__,
                    )
                    return
                if _recover_completed_turn(resident_id, continuation_id, claimed):
                    return
                try:
                    terminal_applied_job = _settle_failed_job(resident_id, continuation_id, claimed, exc)
                except Exception as error:
                    finalization_retry.record_failure(
                        resident_id, claimed.job, error, "failed", error=str(exc),
                        error_code=getattr(exc, "error_code", ""), error_details=getattr(exc, "error_details", {}),
                        usage=getattr(exc, "usage", {}),
                    )
                return
    finally:
        if terminal_applied_job:
            resident_input_queue_domain.acknowledge_execution(terminal_applied_job)
        finish_resident_continuation(resident_id)


def _stopped_before_dispatch(job: Mapping[str, Any]) -> bool:
    """An accepted Stop can settle locally before any dispatch or submission."""
    return bool(job.get("stop_requested_at")) and not any(
        job.get(field) for field in ("dispatched_at", "execution_request", "submitted_at")
    )


def _claim_job(resident_id: str, continuation_id: str, claimed: _ContinuationJob) -> bool:
    """Read the continuation's Job and bind its backend; False when the continuation has nothing to run."""

    from .deferred_restart import blocks_new_execution
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return False
        job = resident_execution_work.read(record)
        if (not resident_execution_work.matches_continuation(job, continuation_id)
                or finalization_retry.retry_wait(job) != 0):
            return False
        claimed.job, claimed.record = dict(job), dict(record)
        if job.get("finalization_retry"):
            return True
        if resident_execution_work.is_execution_held(job):
            return False
        if resident_restart_handoff.pending(record, job) or blocks_new_execution(record, job):
            return False
        if _stopped_before_dispatch(job):
            raise resident_domain_common.ResidentTurnCancelled("Resident stopped before dispatch")
        try:
            if not job.get("execution_continuation"):
                bind_before_execution(record, str(job.get("actor") or ""))
        except AccountChoiceRequired:
            raise  # The ordinary failure finalizer releases this input and its reservation.
        except DefaultAccountUnavailable:
            return False  # Leave the durable input pending until observations recover.
        job = resident_execution_work.read(record)
        dispatched_at = str(job.get("dispatched_at") or resident_domain_common.now_iso())
        job["dispatched_at"] = dispatched_at
        claimed.job = dict(job)
        claimed.record = dict(record)
    return True


def _run_claimed_job(resident_id: str, continuation_id: str, claimed: _ContinuationJob) -> bool:
    """Run the claimed Job as what it is; True when the queue advanced to a next Job of this continuation."""

    record_snapshot, current_job = claimed.record, claimed.job
    retry = current_job.get("finalization_retry") or {}
    if retry.get("action") == "completed":
        details = retry["details"]
        return _apply_turn_or_defer(resident_id, continuation_id, claimed, details["updated_record"], details["completed_at"])
    if retry.get("action") == "fork_created":
        return _create_resident_session(resident_id, continuation_id, record_snapshot, current_job)
    if retry.get("action") == "bootstrap":
        return _run_bootstrap_turn(resident_id, continuation_id, record_snapshot, current_job)
    if retry.get("action") == "compact":
        return _run_compaction(resident_id, continuation_id, record_snapshot, current_job)
    if _recover_completed_turn(resident_id, continuation_id, claimed):
        return False
    resident_catalog.ensure_resident_agent(record_snapshot, actor=str(current_job.get("actor") or ""))
    if str(current_job.get("operation") or "") in {
        "context_fork_create",
    }:
        return _create_resident_session(resident_id, continuation_id, record_snapshot, current_job)
    if _completion_applied(current_job):
        return _finish_or_defer(resident_id, current_job, "applied", _finalize_applied_execution,
                                continuation_id, current_job)
    if (
        current_job.get("bootstrap_session")
        and not resident_backend.record_session_id(record_snapshot)
    ):
        return _run_bootstrap_turn(resident_id, continuation_id, record_snapshot, current_job)
    if resident_execution_work.is_compact(current_job):
        return _run_compaction(resident_id, continuation_id, record_snapshot, current_job)
    return _run_turn(resident_id, continuation_id, claimed)


def _create_resident_session(
    resident_id: str, continuation_id: str, record_snapshot: dict[str, Any], current_job: dict[str, Any],
) -> bool:
    """A ``context_fork_create`` Job creates the Resident's session, compacting inherited context first."""

    retry = current_job.get("finalization_retry") or {}
    if retry.get("action") == "fork_created":
        details = retry["details"]
    else:
        if _completion_applied(current_job):
            return _finish_or_defer(resident_id, current_job, "applied", _finalize_applied_execution,
                                    continuation_id, current_job)
        thread, initial_compaction = _created_session_thread(record_snapshot, current_job, continuation_id)
        details = {"backend_route_id": thread.get("backend_route_id"), "usage": initial_compaction.get("usage")}
    return _finish_or_defer(resident_id, current_job, "fork_created", _apply_created_session,
                            continuation_id, current_job, **details)


def _apply_created_session(resident_id, continuation_id, current_job, *, backend_route_id, usage):
    from . import initialization_credits as resident_initialization_credits

    applied_creation_job: dict[str, Any] = {}
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return False
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(
            job,
            continuation_id,
        ) or job.get("execution_id") != current_job.get("execution_id"):
            return False
        now = resident_domain_common.now_iso()
        record.update({
            "session_state": "active",
            "last_error": "",
            "updated_at": now,
        })
        record.pop("last_runtime_error", None)
        record["backend_route_id"] = str(backend_route_id or record.get("backend_route_id") or "")
        record["session_created_via"] = "execution_service"
        if _requires_initial_context_compaction(record):
            compacted_at = resident_domain_common.now_iso()
            record.update({
                "context_compaction_state": "completed",
                "context_compacted_at": compacted_at,
            })
            record = _with_compacted_context_usage(
                record,
                usage if isinstance(usage, dict) else {},
            )
        resident_initialization_credits.promote(record, job)
        _mark_completion_applied(job, now)
        resident_execution_work.write(record, job)
        resident_record_domain.save_resident_record(record, commit_configuration=True)
        applied_creation_job = dict(job)
    return _finalize_applied_execution(
        resident_id,
        continuation_id,
        applied_creation_job,
    )


def _created_session_thread(
    record_snapshot: dict[str, Any], current_job: dict[str, Any], continuation_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The created (or recovered) session thread, and the initial compaction of inherited context."""

    existing_session_id = resident_backend.record_session_id(
        record_snapshot
    )
    recovery_result = None
    if current_job.get('initialization_recovery'):
        from .initialization import run as recover_initialization
        recovery_result = recover_initialization(record_snapshot, current_job, continuation_id)
        thread = recovery_result['thread']
    elif (
        _requires_initial_context_compaction(record_snapshot)
        and existing_session_id
    ):
        if not current_job.get('initial_compaction_operation_id'):
            raise RuntimeError('已有会话的首轮压缩状态未知；请使用 RetryResidentInitialization 恢复')
        existing_session = resident_backend.session_record_for_binding(
            resident_backend.execution_binding_id(record_snapshot)
        )
        thread = {
            "id": existing_session_id,
            "sessionId": existing_session_id,
            "backend_route_id": str(
                existing_session.get("backend_route_id")
                or record_snapshot.get("backend_route_id")
                or ""
            ),
        }
    else:
        thread = resident_session_backend_domain.create_exact_resident_session(
            record_snapshot,
            current_job,
        )
    if not resident_backend.session_id(
        thread.get("sessionId") or thread.get("id")
    ):
        raise RuntimeError(
            f"{resident_backend.backend_label(record_snapshot)} "
            "Resident creation returned no session id"
        )
    initial_compaction: dict[str, Any] = {}
    if recovery_result is not None:
        initial_compaction = recovery_result
    elif _requires_initial_context_compaction(record_snapshot):
        initial_compaction = _compact_inherited_resident_context(
            record_snapshot,
            current_job,
            thread,
            continuation_id=continuation_id,
        )
    return thread, initial_compaction


def _run_bootstrap_turn(
    resident_id: str, continuation_id: str, record_snapshot: dict[str, Any], current_job: dict[str, Any],
) -> bool:
    """The first turn of a Resident without a session creates the session as it runs."""

    retry = current_job.get("finalization_retry") or {}
    if retry.get("action") == "bootstrap":
        fields = retry["details"]["updated_record"]
    else:
        updated = complete_bootstrap_codex_session(record_snapshot, current_job)
        fields = {key: updated[key] for key in _BOOTSTRAP_RECORD_FIELDS if key in updated}
    return _finish_or_defer(resident_id, current_job, "bootstrap", _finish_bootstrap_turn,
                            continuation_id, current_job, updated_record=fields)


def _finish_bootstrap_turn(resident_id, continuation_id, current_job, *, updated_record):
    job_actor = resident_execution_work.request_actor(current_job)
    applied = _apply_bootstrap_turn(resident_id, current_job, updated_record)
    if applied is None:
        return False
    is_current, completed_bootstrap_job = applied
    if not is_current:
        # Another command replaced the Job during the turn.
        resident_input_queue_domain.acknowledge_execution(completed_bootstrap_job)
        return False
    # Messages that arrived during the first turn wait in its
    # queue; the shared finalizer starts the next one.
    queue_advanced = _finalize_applied_execution(
        resident_id,
        continuation_id,
        completed_bootstrap_job,
    )
    if _lineage_notifiable_execution(
        completed_bootstrap_job
    ):
        _notify_lineage_message_completed(
            resident_id,
            str(
                completed_bootstrap_job.get("actor")
                or job_actor
            ),
            str(
                completed_bootstrap_job.get("user_message_id")
                or ""
            ),
            completed_at=str(
                updated_record.get("updated_at")
                or resident_domain_common.now_iso()
            ),
            **_lineage_terminal_fact_fields(
                completed_bootstrap_job
            ),
        )
    return queue_advanced


def _apply_bootstrap_turn(
    resident_id: str, current_job: dict[str, Any], updated_record: dict[str, Any],
) -> tuple[bool, dict[str, Any]] | None:
    """Store the first turn's session facts; whether its Job is still the current one, and that Job.

    None when the Resident is gone.
    """

    completed_bootstrap_job = current_job
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return None
        for key in _BOOTSTRAP_RECORD_FIELDS:
            if key in updated_record:
                record[key] = updated_record[key]
        record.pop("last_runtime_error", None)
        resident_record_domain.save_resident_record(record)
        persisted_job = resident_execution_work.read(record)
        applied = str(persisted_job.get("execution_id") or "") == str(
            completed_bootstrap_job.get("execution_id") or ""
        )
        if applied:
            _mark_completion_applied(
                persisted_job,
                str(updated_record.get("updated_at") or resident_domain_common.now_iso()),
            )
            resident_execution_work.write(record, persisted_job)
            completed_bootstrap_job = dict(persisted_job)
    return applied, completed_bootstrap_job


def _run_compaction(
    resident_id: str, continuation_id: str, record_snapshot: dict[str, Any], current_job: dict[str, Any],
) -> bool:
    """A ``/compact`` Job compacts the backend session and reports the result in the Conversation."""

    retry = current_job.get("finalization_retry") or {}
    if retry.get("action") == "compact":
        details = retry["details"]
    else:
        updated, detail = _compact_resident_backend(record_snapshot, current_job)
        details = {"compact_updated": {key: updated[key] for key in _COMPACTION_RECORD_FIELDS if key in updated},
                   "compact_detail": detail}
    return _finish_or_defer(resident_id, current_job, "compact", _finish_compaction,
                            continuation_id, current_job, **details)


def _finish_compaction(resident_id, continuation_id, current_job, *, compact_updated, compact_detail):
    if not _apply_compaction(resident_id, continuation_id, current_job, compact_updated, compact_detail):
        return False
    if not resident_input_queue_domain.acknowledge_execution(current_job):
        return False
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return False
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(
            job,
            continuation_id,
        ) or str(job.get("execution_id") or "") != str(current_job.get("execution_id") or ""):
            return False
        now = resident_domain_common.now_iso()
        queue = resident_execution_work.waiting_input_queue(job)
        if queue:
            next_job = resident_execution_work.pop_next_waiting(queue)
            resident_execution_work.promote_queue_item(
                job,
                next_job,
                queue,
                now,
                retain_continuation=True,
            )
            record["session_state"] = resident_record_domain.record_backend_session_state(record)
            resident_execution_work.write(record, job)
            resident_record_domain.save_resident_record(record)
            return True
        record["session_state"] = "active"
        record["last_error"] = ""
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
        resident_execution_work.clear(record)
    return False


def _apply_compaction(
    resident_id: str,
    continuation_id: str,
    current_job: dict[str, Any],
    compact_updated: dict[str, Any],
    compact_detail: str,
) -> bool:
    """Record a finished compaction; False when the continuation no longer owns the Job."""

    scope_label = str(current_job.get("compact_scope_label") or "Resident Session")
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return False
        job = resident_execution_work.read(record)
        if (not resident_execution_work.matches_continuation(job, continuation_id)
                or job.get("execution_id") != current_job.get("execution_id")):
            return False
        now = resident_domain_common.now_iso()
        resident_lifecycle_domain.append_conversation_message(
            resident_domain_common.record_resident_id(record),
            resident_input_queue_domain.compact_portal_command_message(
                resident_session_backend_domain.compact_portal_result(
                    "completed",
                    scope_label,
                    backend_label=resident_backend.backend_label(record),
                    detail=compact_detail,
                ),
                str(current_job.get("actor") or ""),
                reply_to_message_id=str(
                    current_job.get("user_message_id") or ""
                ),
            ),
            terminal_notice=True,
        )
        resident_conversation_stream.get_repository().set_input_state(
            resident_domain_common.record_resident_id(record),
            str(current_job.get("user_message_id") or ""),
            "completed",
        )
        for key in _COMPACTION_RECORD_FIELDS:
            if key in compact_updated:
                record[key] = compact_updated[key]
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
        _mark_completion_applied(job, now)
        resident_execution_work.write(record, job)
    return True


def _run_turn(resident_id: str, continuation_id: str, claimed: _ContinuationJob) -> bool:
    """An ordinary Job is a turn of the Resident's backend session."""

    record_snapshot = claimed.record
    assistant_item, updated_record = send_to_resident_backend(record_snapshot, claimed.job)
    claimed.completed_record = dict(updated_record)
    return _apply_turn_or_defer(resident_id, continuation_id, claimed, updated_record,
                                 str(assistant_item.get("created_at") or resident_domain_common.now_iso()))


_COMPLETED_RECORD_FIELDS = ("session_state", "last_token_usage", "last_token_usage_at", "last_turn_usage",
                            "last_turn_usage_at", "last_model_context_window", "last_error")


_BOOTSTRAP_RECORD_FIELDS = (*_COMPLETED_RECORD_FIELDS, "session_created_via", "updated_at")
_COMPACTION_RECORD_FIELDS = ("last_token_usage", "last_token_usage_at", "last_model_context_window")


def _finish_or_defer(resident_id, job, action, finish, *args, **details):
    """Keep the terminal result needed to repeat just this local finalizer."""
    try:
        return finish(resident_id, *args, **details)
    except Exception as error:
        finalization_retry.record_failure(resident_id, job, error, action, **details)
        return False


def _apply_turn_or_defer(resident_id, continuation_id, claimed, updated_record, completed_at):
    fields = {key: updated_record[key] for key in _COMPLETED_RECORD_FIELDS if key in updated_record}
    return _finish_or_defer(resident_id, claimed.job, "completed", _apply_completed_turn,
                            continuation_id, claimed, updated_record=fields, completed_at=completed_at)


def _apply_completed_turn(resident_id: str, continuation_id: str, claimed: _ContinuationJob,
                          updated_record: dict[str, Any], completed_at: str) -> bool:
    """Apply one committed delivery; retries do not call the Provider again."""
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return False
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(job, continuation_id):
            return False
        if (job.get("execution_id"), job.get("user_message_id")) != (
            claimed.job.get("execution_id"), claimed.job.get("user_message_id"),
        ):
            return False
        if not _completion_applied(job):
            for key in _COMPLETED_RECORD_FIELDS:
                if key in updated_record:
                    record[key] = updated_record[key]
            now = resident_domain_common.now_iso()
            record["session_state"] = "active"
            record["updated_at"] = now
            resident_record_domain.save_resident_record(record)
            _mark_completion_applied(job, now)
            resident_execution_work.write(record, job)
        # Delivery may have submitted a new Execution through its
        # own job copy. Finalize the persisted binding, not the
        # pre-delivery snapshot which can still lack its ID.
        claimed.job = dict(job)
    current_job = claimed.job
    queue_advanced = _finalize_applied_execution(
        resident_id,
        continuation_id,
        current_job,
    )
    _notify_lineage_message_completed(
        resident_id,
        str(
            current_job.get("actor")
            or claimed.record.get("created_by")
            or ""
        ),
        str(current_job.get("user_message_id") or ""),
        # A streamed answer can precede the Execution's terminal commit.
        # The persisted application receipt is observed after that commit and
        # remains stable if finalization is retried.
        completed_at=str(current_job.get("completion_applied_at") or completed_at),
        **_lineage_terminal_fact_fields(current_job),
    )
    return queue_advanced


def _recover_completed_turn(resident_id: str, continuation_id: str, claimed: _ContinuationJob) -> bool:
    """A committed input is authoritative even if Resident finalization failed."""
    message_id = str(claimed.job.get("user_message_id") or "")
    if not message_id or str(claimed.job.get("operation") or ""):
        return False
    state = resident_conversation_stream.get_repository().input_state(resident_id, message_id)
    if state.get("state") != "completed":
        return False
    _apply_turn_or_defer(
        resident_id, continuation_id, claimed, claimed.completed_record or claimed.record,
        str(state.get("updated_at") or resident_domain_common.now_iso()),
    )
    return True


def _settle_failed_job(
    resident_id: str, continuation_id: str, claimed: _ContinuationJob, exc: Exception,
) -> dict[str, Any]:
    """Record the claimed Job's failure and move the queue past it.

    Returns the Job whose failure was applied, which the continuation
    acknowledges as it ends; empty when none was applied.
    """

    current_job = claimed.job
    if not resident_input_queue_domain.reconcile_queued_turn_inputs(
        resident_id, str(current_job.get("execution_id") or ""), turn_finished=True,
    ):
        return {}
    error_message = resident_backend_failure_message(claimed.record, str(exc))
    terminal_applied_job: dict[str, Any] = {}
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id) or {}
        if not record:
            return terminal_applied_job
        job = resident_execution_work.read(record)
        if not resident_execution_work.matches_continuation(job, continuation_id):
            return terminal_applied_job
        now = resident_domain_common.now_iso()
        runtime_error = resident_record_domain.runtime_error_payload(
            error_message,
            code=getattr(exc, "error_code", ""),
            details=getattr(exc, "error_details", None),
        )
        failed_usage = getattr(exc, "usage", None)
        resident_input_queue_domain.persist_failed_execution_message(
            resident_id,
            job,
            error_message,
            runtime_error,
            failed_at=now,
        )
        if failed_usage:
            record["last_turn_usage"] = dict(failed_usage)
            record["last_turn_usage_at"] = now
        terminal_applied_job = dict(job)
        if resident_execution_work.is_compact(current_job):
            _report_failed_compaction(record, current_job, error_message, runtime_error)
        _close_failed_job(resident_id, current_job, record, job, now, error_message, runtime_error)
    return terminal_applied_job


def _report_failed_compaction(
    record: dict[str, Any], current_job: dict[str, Any], error_message: str, runtime_error: dict[str, Any],
) -> None:
    scope_label = str(current_job.get("compact_scope_label") or "Resident Session")
    resident_lifecycle_domain.append_conversation_message(
        resident_domain_common.record_resident_id(record),
        resident_input_queue_domain.compact_portal_command_message(
            resident_session_backend_domain.compact_portal_result(
                "failed",
                scope_label,
                error_message,
                backend_label=resident_backend.backend_label(record),
            ),
            str(current_job.get("actor") or ""),
            reply_to_message_id=str(
                current_job.get("user_message_id") or ""
            ),
        ),
        terminal_notice=True,
    )
    resident_conversation_stream.get_repository().set_input_state(
        resident_domain_common.record_resident_id(record),
        str(current_job.get("user_message_id") or ""),
        "failed",
        error=runtime_error,
    )


def _close_failed_job(
    resident_id: str,
    current_job: dict[str, Any],
    record: dict[str, Any],
    job: dict[str, Any],
    now: str,
    error_message: str,
    runtime_error: dict[str, Any],
) -> None:
    """Promote the next waiting input after a failed turn, or leave the Resident with the failure."""

    if str(current_job.get("operation") or "") not in {
        "context_fork_create",
    } and resident_input_queue_domain.promote_queue_after_failed_execution(
        job,
        resident_id,
        now,
        error_message,
        runtime_error,
    ):
        record["session_state"] = resident_record_domain.record_backend_session_state(record)
        record["last_error"] = ""
        record.pop("last_runtime_error", None)
        record["updated_at"] = now
        resident_execution_work.write(record, job)
        resident_record_domain.save_resident_record(record)
    else:
        record["session_state"] = (
            "failed" if current_job.get('operation') == 'context_fork_create'
            else "active" if resident_backend.record_session_id(record) else "failed"
        )
        record["last_error"] = error_message[:1000]
        record["last_runtime_error"] = runtime_error
        record["updated_at"] = now
        job.update({
            "outcome": "failed",
            "error": error_message[:1000],
            "runtime_error": runtime_error,
            "updated_at": now,
            "finished_at": now,
        })
        resident_execution_work.write(record, job)
        resident_record_domain.save_resident_record(record)
    if _lineage_notifiable_execution(current_job):
        _notify_lineage_message_terminal(
            resident_id,
            str(
                current_job.get("actor")
                or record.get("created_by")
                or ""
            ),
            str(current_job.get("user_message_id") or ""),
            terminal_status="failed",
            completed_at=now,
            **_lineage_terminal_fact_fields(
                current_job
            ),
        )


def _active_resident_continuations() -> int:
    return resident_execution_work.active_continuation_count()


def _prepare_resident_continuation(record: dict[str, Any]) -> tuple[str, str] | None:
    resident_id = str(record.get("resident_id") or "")
    if not resident_id:
        return None
    if resident_record_domain.lifecycle_operations().pending(resident_id):
        return None
    job = resident_execution_work.read(record)
    clear_stale_error = bool(
        resident_execution_work.is_active(job)
        and str(record.get("last_error") or "")
    )
    from .deferred_restart import blocks_new_execution
    if resident_restart_handoff.pending(record, job) or blocks_new_execution(record, job):
        return None
    if not resident_execution_work.continuation_needed(record, job):
        if clear_stale_error:
            record["last_error"] = ""
            record["updated_at"] = resident_domain_common.now_iso()
            resident_record_domain.save_resident_record(record)
        return None
    if job.get("finalization_retry"):
        # The terminal fact and continuation are already bound. Retrying
        # finalization must not repeat account binding or preparation writes.
        return resident_id, str(job["continuation_id"])
    if not _stopped_before_dispatch(job):
        try:
            bind_before_execution(record, str(job.get("actor") or ""))
        except AccountChoiceRequired:
            # Start a waiter to recheck the configuration and finalize this exact input.
            pass
        except DefaultAccountUnavailable:
            return None
        else:
            job = resident_execution_work.read(record)
            job["dispatched_at"] = resident_domain_common.now_iso()
    if not str(job.get("continuation_id") or "").strip():
        job.update(resident_execution_work.continuation_fields(record))
    continuation_id = str(job.get("continuation_id") or "")
    # Attaching a waiter is a local mutation. It observes Execution state after
    # starting; a status RPC here would hold the aggregate lock during network IO.
    resident_execution_work.write(record, job)
    record["session_state"] = resident_record_domain.record_backend_session_state(record)
    record["last_error"] = ""
    record["updated_at"] = resident_domain_common.now_iso()
    resident_record_domain.save_resident_record(record)
    return resident_id, continuation_id


def _resident_continuation_order_key(job: dict[str, Any]) -> tuple[str, str]:
    timestamp = str(
        job.get("enqueued_at")
        or job.get("started_at")
        or job.get("prompt_built_at")
        or job.get("updated_at")
        or ""
    )
    return timestamp or "9999-12-31T23:59:59Z", str(job.get("execution_id") or "")


def resume_resident_execution(
    resident_id: str,
) -> dict[str, int | float]:
    """Attach a completion waiter to one newly persisted execution binding."""

    with resident_state_scope(resident_id, "resident.resume_execution"):
        return _resume_resident_execution_scoped(resident_id)


def _resume_resident_execution_scoped(resident_id: str) -> dict[str, int | float]:
    """Resume one Resident while its aggregate scope is bound."""
    from . import delivery_work as resident_delivery_work

    try:
        resident_delivery_work.drain(resident_id)
    except Exception as exc:
        # Publication failure must not prevent an accepted turn from starting.
        # The committed outbox remains available to the recovery scan.
        print(f"Resident delivery publication pending for {resident_id}: {type(exc).__name__}", file=sys.stderr)

    target_id = str(resident_id or "").strip()
    started = {"residents": 0, "active": _active_resident_continuations()}
    job: tuple[str, str] | None = None
    # Most resumes find a waiter already attached. Decide that from committed
    # state; the state scope is taken only to attach one, and re-checks.
    record = resident_execution_engine_domain.resident_record_for_execution(target_id)
    if record is None:
        raise KeyError("resident not found")
    if not resident_catalog.registration_ready(record):
        return started
    control = resident_execution_engine_domain.read_resident_execution_control(target_id)
    wait = finalization_retry.retry_wait(control)
    if wait != 0:
        if wait is not None:
            started["retry_at"] = control["finalization_retry"]["retry_at"]
        return started
    if not resident_execution_work.continuation_needed(record, control) and not (
        resident_execution_work.is_active(control) and str(record.get("last_error") or "")
    ):
        return started
    with resident_record_domain.state_lock(resident_id):
        record = resident_execution_engine_domain.resident_record_for_execution(target_id)
        if record is None:
            raise KeyError("resident not found")
        # Ordinary inputs keep their current session, regardless of tool metadata.
        job = _prepare_resident_continuation(record)
    if job:
        current_id, continuation_id = job
        start_resident_continuation(
            resident_execution_engine_domain.resident_record_for_execution(current_id) or {"resident_id": current_id},
            continuation_id,
        )
        started["residents"] = 1
    # The one continuation owns snapshots and replay; recovery only starts it.
    started["active"] = _active_resident_continuations()
    return started


def resume_pending_resident_executions() -> dict[str, Any]:
    started: dict[str, Any] = {
        "residents": 0,
        "active": 0,
        "errors": 0,
    }
    jobs: list[tuple[str, str]] = []
    started["active"] = _active_resident_continuations()
    from .deferred_restart import reconcile as reconcile_deferred_restarts
    reconcile_deferred_restarts()
    from .work_recovery import reconcile_failed_work
    from .released_executions import reconcile as reconcile_released_executions
    started["released_executions"] = reconcile_released_executions()
    started["failed_work_recoveries"] = reconcile_failed_work()
    from . import delivery_work as resident_delivery_work
    resident_delivery_work.recover()
    residents = resident_execution_work.pending_records()
    execution_work_records = resident_execution_work.read_many(residents)
    candidates: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for record in residents:
        resident_id = str(record.get("resident_id") or "")
        try:
            with resident_state_scope(
                resident_id,
                "resident.recovery_scan",
            ):
                if not resident_catalog.registration_ready(record):
                    continue
                record_copy = dict(record)
                execution_work = execution_work_records.get(resident_id, {})
                if resident_execution_work.is_active(execution_work):
                    wait = finalization_retry.retry_wait(execution_work)
                    if wait is None:
                        continue
                    if wait > 0:
                        started.setdefault("retry_times", {})[resident_id] = execution_work["finalization_retry"]["retry_at"]
                        continue
                if not resident_execution_work.is_active(execution_work):
                    for intent in (execution_work.get(resident_execution_work.CONVERSATION_PROJECTION_INTENTS) or {}).values():
                        resident_lifecycle_domain.append_conversation_message(
                            resident_id, dict(intent["message"]),
                            terminal_notice=resident_input_queue_domain.is_terminal_notice_intent(intent),
                        )
                        with resident_record_domain.state_lock(resident_id):
                            resident_execution_work.complete_conversation_projection(
                                record_copy,  execution_id=intent['execution_id'],
                                message_id=intent['message']['message_id'],
                            )
                if (execution_work.get('execution_id') and not resident_execution_work.is_active(execution_work)
                        and resident_execution_work.submitted_execution_id(execution_work) and not execution_work.get('execution_acknowledged')):
                    resident_input_queue_domain.acknowledge_execution(execution_work)
                if resident_execution_work.continuation_needed(record_copy, execution_work):
                    candidates.append((_resident_continuation_order_key(execution_work), record_copy))
        except Exception as exc:
            started["errors"] += 1
            print(
                "Resident execution recovery skipped Resident "
                f"{resident_id}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
    candidates.sort(key=lambda item: (item[0], str(item[1].get("resident_id") or "")))
    for _order_key, record in candidates:
        resident_id = str(record.get("resident_id") or "")
        try:
            with resident_state_scope(
                resident_id,
                "resident.recovery_prepare",
            ):
                with resident_record_domain.state_lock(resident_id):
                    current_record = resident_record_domain.find_resident(resident_id) or {}
                    prepared = _prepare_resident_continuation(current_record)
                    if prepared:
                        jobs.append(prepared)
        except Exception as exc:
            started["errors"] += 1
            print(
                "Resident execution recovery could not prepare Resident "
                f"{resident_id}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    for resident_id, continuation_id in jobs:
        try:
            record = resident_record_domain.find_resident(resident_id) or {"resident_id": resident_id}
            start_resident_continuation(record, continuation_id)
            started["residents"] += 1
        except Exception as exc:
            started["errors"] += 1
            print(
                "Resident execution recovery could not start Resident "
                f"{resident_id}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
    started["active"] = _active_resident_continuations()
    return started


def _lineage_delivery_profile(job: Mapping[str, Any]) -> dict[str, Any]:
    """How a Lineage asked this input to run (see lineage_program_resident_inputs)."""

    lineage_id = str(job.get("lineage_id") or "").strip()
    message_id = str(job.get("user_message_id") or "").strip()
    if not lineage_id or not message_id:
        return {}
    from ..lineage import program_resident_inputs as lineage_program_resident_inputs

    # A failed read cannot turn an isolated business input into a shared-session turn.
    return lineage_program_resident_inputs.delivery_profile(lineage_id, message_id)


def text_only_input_snapshot(resident_id, actor, *, text):
    """Authenticated, read-only current assembly for the explicit text path.

    Uses the same runtime authorization and system-parts owners as submission.
    This is input/configuration evidence, never effective tool confirmation.
    """
    from management_portal.execution.prompt.agent_prompt_context import system_parts_revision
    current = read_resident_runtime_settings(resident_id, actor)
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True).record
        settings = resident_runtime_domain.read_resident_runtime_settings(record)
        if resident_runtime_domain.resident_settings_revision(record, settings) != current['settings_revision']:
            raise ValueError('Resident settings changed during text snapshot')
        job = {'actor': actor, 'raw_message': text,
               'execution_constraints': {'version': 1, 'text_only': True, 'context': 'fresh'}}
        validate_text_only_input(job)
        resident_execution_engine_domain.resident_execution_runtime_options(record, job)
        instructions = resident_prompt_domain.resident_system_instructions(record, job, settings=settings)
        return {'settings_revision': current['settings_revision'],
                'system_parts_revision': system_parts_revision(instructions),
                'backend': resident_backend.execution_backend(record),
                'account': resident_backend.execution_account(record),
                'settings': settings}


def validate_text_only_input(job):
    """An explicit internal job contract; it does not attest disabled tools."""
    constraints = job.get('execution_constraints')
    if constraints is None:
        return None
    if not fresh_text_constraints(constraints):
        raise ValueError('Unsupported execution constraints')
    for field in ('input_media', 'context_refs', 'additional_skills', 'runtime_context', 'fork_context_input'):
        value = job.get(field)
        if field == 'context_refs' and isinstance(value, dict):
            value = any(v for k, v in value.items() if k not in {'updated_at', 'updated_by'})
        if value:
            raise ValueError('text_only input cannot include ' + field)
    if not isinstance(job.get('raw_message'), str) or not job['raw_message'].strip():
        raise ValueError('text_only input requires explicit text')
    return dict(constraints)


def _build_resident_execution_request(record, job):
    admitted = _lineage_delivery_profile(job).get('execution_constraints')
    if admitted is not None:
        if job.get('execution_constraints') is not None and not fresh_text_constraints(job['execution_constraints']):
            raise ValueError('Job constraints differ from the admitted input')
        job['execution_constraints'] = dict(admitted)
    constraints = validate_text_only_input(job)
    if constraints is not None:
        delivery = _lineage_delivery_profile(job)
        scoped = resident_input_scope.get(resident_domain_common.record_resident_id(record), str(job.get('user_message_id') or ''))
        if not scoped and not delivery.get('isolated'):
            raise ValueError('text_only requires an admitted fresh input')
    request = _build_resident_execution_request_unrestricted(record, job)
    if constraints is not None:
        from management_portal.execution.session.input_binding import input_binding_id
        if request.input_media or (request.session.mode != 'stateless' and
                request.session.binding_id != input_binding_id(request.agent_id, job['user_message_id'])):
            raise ValueError('text_only requires an input-scoped text execution')
        # This explicit contract sends exactly the admitted text. Ordinary
        # conversation envelopes remain owned by the normal prompt path;
        # identity/authorization/system rules still travel as system parts.
        request = replace(request, prompt=job['raw_message'], runtime_options={**request.runtime_options,
                          'execution_constraints': constraints})
    return request


def _build_resident_execution_request_unrestricted(
    record: dict[str, Any],
    job: dict[str, Any],
) -> object:
    from . import execution_request

    scope = resident_input_scope.get(resident_domain_common.record_resident_id(record), str(job.get("user_message_id") or ""))
    if scope and scope["actor"] != resident_execution_work.request_actor(job):
        raise PermissionError("Resident job differs from its input caller")
    delivery = _lineage_delivery_profile(job)
    # A fresh-context run (an isolated input or timer/file-triggered work)
    # leaves the Resident's session alone.
    fresh_context = bool(scope) or bool(delivery.get("isolated"))
    if resident_backend.execution_backend(record) == "provider_api":
        return execution_request.build_model_api_request(
            record, job, scoped=bool(scope), fresh_context=fresh_context,
            system_instructions=resident_prompt_domain.resident_system_instructions,
        )
    if (
        not fresh_context
        and _requires_initial_context_compaction(record)
        and not _initial_context_compaction_completed(record)
    ):
        raise RuntimeError(
            "压缩继承上下文尚未准备完成；请重试分支初始化，不能以完整上下文继续运行"
        )
    return execution_request.build_native_turn_request(
        record, job, scoped=bool(scope), fresh_context=fresh_context,
        system_instructions=resident_prompt_domain.resident_system_instructions,
    )


def _send_resident_execution(
    record: dict[str, Any],
    job: dict[str, Any],
    *,
    persist_messages: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from management_portal.execution.accounts.accounts import default_execution_accounts
    if (
        resident_execution_engine_domain.resident_execution_cancellation_requested(
            resident_domain_common.record_resident_id(record),
            str(job.get("execution_id") or ""),
            str(job.get("user_message_id") or ""),
        )
        and not resident_execution_work.submitted_execution_id(job)
    ):
        raise resident_domain_common.ResidentTurnCancelled(
            "Resident turn was stopped before Execution request construction"
        )
    carried_infos: list[dict[str, Any]] = []

    def build_request() -> ExecutionRequest:
        request = _build_resident_execution_request(record, job)
        if resident_input_scope.get(
            resident_domain_common.record_resident_id(record), str(job.get("user_message_id") or "")
        ) or _lineage_delivery_profile(job).get("isolated") or resident_execution_work.is_compact(job):
            return request
        # Held info messages travel once, at the front of the next request.
        original = str(request.prompt or "")
        prompt, carried = resident_held_infos.attach(record, original)
        return replace(request, prompt=prompt, metadata={**request.metadata, "resident_carried_infos": carried})

    request = resident_execution_engine_domain.durable_resident_execution_request(record, job, build_request)
    carried_infos = list(request.metadata.get("resident_carried_infos") or [])
    resident_held_infos.consume(
        record, carried_infos, request_message_id=str(job.get("user_message_id") or ""),
    )
    try:
        # Retain the inputs so cancellation or failure can put them back in the Mailbox.
        resident_execution_work.retain_input_checkpoint(record, job, carried_infos)
    except Exception as exc:  # noqa: BLE001 - the checkpoint never blocks execution
        print(f"Execution input checkpoint not recorded for {resident_domain_common.record_resident_id(record)}: {type(exc).__name__}: {exc}", file=sys.stderr)
    actor = str(request.actor or "")
    backend = str(request.provider or "")
    service = execution_port.service()
    execution_id = resident_execution_engine_domain.bind_or_resume_resident_execution(
        service,
        request,
        record,
        job,
    )
    cancellation_requested = resident_execution_engine_domain.resident_execution_cancellation_requested(
        resident_domain_common.record_resident_id(record),
        str(job.get("execution_id") or ""),
        str(job.get("user_message_id") or ""),
    )
    if cancellation_requested:
        service.cancel(
            execution_id,
            actor=actor,
            reason="execution cancelled by caller",
        )
    snapshot = resident_execution_engine_domain.wait_for_resident_execution(
        service,
        execution_id=execution_id,
        actor=actor,
        resident_id=resident_domain_common.record_resident_id(record),

        user_message_id=str(job.get("user_message_id") or ""),
        persist_messages=persist_messages,
        cancellation_already_requested=cancellation_requested,
    )
    result = (
        snapshot.get("result")
        if isinstance(snapshot.get("result"), dict)
        else {}
    )
    status = str(result.get("status") or snapshot.get("status") or "")
    raw_usage = (
        dict(result.get("usage"))
        if isinstance(result.get("usage"), dict)
        else {}
    )
    usage_projection = resident_domain_common.execution_token_usage_contract(raw_usage)
    # The turn's usage is what the execution counted for its Provider requests,
    # whether the turn completed, failed or was stopped.
    usage = resident_domain_common.clean_token_usage(result.get("accounted_usage")) or resident_domain_common.clean_token_usage(
        usage_projection.get("turn_usage")
    )
    if status == "cancelled" or resident_execution_engine_domain.resident_execution_cancellation_requested(
        resident_domain_common.record_resident_id(record),
        str(job.get("execution_id") or ""),
        str(job.get("user_message_id") or ""),
    ):
        raise resident_domain_common.ResidentTurnCancelled(
            str(result.get("error") or "execution was cancelled"), usage=usage,
        )
    if status != "completed":
        raise resident_domain_common.ResidentExecutionFailed(snapshot, f"execution ended with status {status}", usage=usage)
    output = (
        result.get("output")
        if isinstance(result.get("output"), dict)
        else {}
    )
    backend_route_id = default_execution_accounts().canonical_route(
        backend, result.get("backend_route_id")
    )
    context_usage = resident_domain_common.clean_token_usage(
        usage_projection.get("context_usage")
    )
    context_window = resident_domain_common.nonnegative_int(
        usage_projection.get("model_context_window"),
        0,
    )
    usage_at = resident_domain_common.now_iso()
    context_usage_at = str(
        usage_projection.get("context_updated_at") or usage_at
    )
    updated = dict(record)
    if "goal" in output:
        updated["codex_goal"] = output.get("goal")
    updated.update(
        {
            "session_state": "active",
            "session_created_via": str(
                record.get("session_created_via")
                or "execution_service"
            ),
            "last_error": "",
        }
    )
    # A fresh-context run says nothing about how full the Resident's own
    # session is, and it ran on no route of the Resident's session.
    own_session = not (
        _lineage_delivery_profile(job)
        or resident_input_scope.get(resident_domain_common.record_resident_id(record), str(job.get("user_message_id") or ""))
    )
    if context_usage and own_session:
        updated["last_token_usage"] = context_usage
        updated["last_token_usage_at"] = context_usage_at
    if usage:
        updated["last_turn_usage"] = usage
        updated["last_turn_usage_at"] = usage_at
    if context_window and own_session:
        updated["last_model_context_window"] = context_window
    if backend_route_id and own_session:
        updated["backend_route_id"] = backend_route_id
    exact_resident_id = resident_domain_common.record_resident_id(record)
    conversation_repository = resident_conversation_stream.get_repository()
    # The Agent Data terminal fact follows the last eligible occurrence in this execution's trace.
    execution = conversation_repository.agent_data.execution(execution_id) or {}
    final_id = execution.get("final_message_id")
    if not final_id:
        raise RuntimeError("Completed Execution has no model reply in the Resident trace")
    conversation_repository.agent_data.record_completion_details(
        execution_id,
        requested_model=str(request.runtime_options.get("model") or "") if not raw_usage.get("model") else "",
        provider_response=output.get("response") if isinstance(output.get("response"), dict) else None,
        input_variant=output.get("input_variant") if isinstance(output.get("input_variant"), dict) else None,
    )
    assistant_item = conversation_repository.public_message(exact_resident_id, final_id)
    if assistant_item["role"] != "agent":
        raise RuntimeError("Completed Execution has no model reply in the Resident trace")
    if persist_messages:
        current = resident_execution_engine_domain.read_resident_execution_control(exact_resident_id)
        if (current.get("execution_id"), current.get("user_message_id"), current.get("actor")) != (
            execution_id, job.get("user_message_id"), job.get("actor")
        ):
            raise RuntimeError("Resident job changed before completion")
        if current.get("stop_requested_at"):
            raise resident_domain_common.ResidentTurnCancelled("execution was cancelled", usage=usage)
    user_message_id = str(job.get("user_message_id") or "").strip()
    if user_message_id:
        conversation_repository.set_input_state(
            exact_resident_id,
            user_message_id,
            "completed",
        )
    return assistant_item, updated


def _prepare_resident_prompt(
    record: dict[str, Any],
    job: dict[str, Any],
) -> dict[str, Any]:

    prepared = dict(job)
    prepared["message"] = str(job.get("effective_message") or job.get("raw_message") or job.get("message") or "")
    prepared["actual_sent_prompt"] = resident_prompt_domain.build_resident_message(record, prepared)
    prepared.pop("runtime_context", None)
    prepared["message"] = prepared["actual_sent_prompt"]
    prepared["prompt_built_at"] = resident_domain_common.now_iso()
    prepared["prompt_builder_version"] = resident_execution_work.PROMPT_BUILDER_VERSION
    return prepared


def _portable_context_execution(
    record: dict[str, Any],
    job: dict[str, Any],
) -> dict[str, Any]:
    if resident_input_scope.get(resident_domain_common.record_resident_id(record), str(job.get("user_message_id") or "")):
        return job
    if _lineage_delivery_profile(job).get("isolated"):
        # A fresh-context run does not use (or consume) the session's seed.
        return job
    resident_id = resident_domain_common.record_resident_id(record)
    prompt_job = dict(job)
    prompt_job.pop("fork_context_input", None)
    prompt_job = _prepare_resident_prompt(record, prompt_job)
    binding_id = resident_backend.execution_binding_id(record)
    # Once this Resident has a turn accepted on the current native session,
    # the provider already owns its conversation. A partial import alone does
    # not establish a turn and may still need the rest of its frozen window.
    stateless = resident_backend.execution_backend(record) == "provider_api"
    if not stateless and execution_port.sessions().has_accepted_input(binding_id, agent_id=resident_id):
        return prompt_job
    if (
        _requires_initial_context_compaction(record)
        and not _initial_context_compaction_completed(record)
    ):
        raise RuntimeError(
            "压缩继承上下文尚未准备完成；不能回退为完整上下文投递"
        )
    if stateless:
        # Stateless requests attach their full snapshot in the API request builder.
        return prompt_job
    snapshot = execution_port.delivery_context_snapshot(
        resident_id, message_id=str(job.get("user_message_id") or ""),
        binding_id=binding_id,
    )
    if snapshot["segments"]:
        prompt_job["fork_context_input"] = {
            "schema": "tfi.provider-context-seed.v1",
            "segments": [{"segment_id": item["segment_id"], "provider_turn_id": item.get("provider_turn_id", "")}
                         for item in snapshot["segments"]],
            "prompt": prompt_job["actual_sent_prompt"],
        }
    return prompt_job


def _deliver_resident_session(
    request: resident_execution_provider.DeliveryRequest,
) -> resident_execution_provider.DeliveryResult:
    record = dict(request.resident)
    job = dict(request.delivery)
    prepared = _portable_context_execution(record, job)
    if not prepared.get("prompt_builder_version") and not resident_input_scope.get(
        str(record.get("resident_id") or ""), str(job.get("user_message_id") or "")
    ):
        prepared = _prepare_resident_prompt(record, prepared)
    assistant_message, resident_updates = _send_resident_execution(
        record,
        prepared,
        persist_messages=request.persist_messages,
    )
    return resident_execution_provider.DeliveryResult(
        assistant_message=assistant_message,
        resident_updates=resident_updates,
    )


resident_execution_provider.bind_session_delivery(_deliver_resident_session)


def send_to_resident_backend(
    record: dict[str, Any],
    job: dict[str, Any],
    *,
    persist_messages: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    resident_catalog.ensure_resident_agent(record, actor=str(job.get("actor") or ""))
    provider = resident_execution_provider.provider_for(record)
    outcome = provider.deliver(
        resident_execution_provider.DeliveryRequest(
            lineage_id=str(record.get("lineage_id") or ""),
            resident_id=resident_domain_common.record_resident_id(record),
            actor_id=str(job.get("actor") or ""),
            message=str(
                job.get("effective_message")
                or job.get("raw_message")
                or job.get("message")
                or ""
            ),
            resident=record,
            delivery=job,
            persist_messages=persist_messages,
        )
    )
    if outcome.assistant_message is None or not outcome.resident_updates:
        raise RuntimeError("Session ExecutionProvider returned an incomplete result")
    return dict(outcome.assistant_message), dict(outcome.resident_updates)


def _with_compacted_context_usage(
    state: dict[str, Any],
    token_usage: object,
) -> dict[str, Any]:
    updated = dict(state)
    usage = resident_domain_common.app_server_token_usage(token_usage)
    usage_field = "last_token_usage"
    usage_at_field = "last_token_usage_at"
    context_window_field = "last_model_context_window"
    updated[usage_field] = usage.context or usage.turn
    updated[usage_at_field] = resident_domain_common.now_iso()
    if usage.model_context_window:
        updated[context_window_field] = usage.model_context_window
    return updated


def _run_resident_session_operation(
    record: dict[str, Any],
    job: dict[str, Any],
    operation: str,
) -> dict[str, Any]:
    def build_request() -> ExecutionRequest:
        if not resident_backend.record_session_id(record):
            raise RuntimeError(f"Resident backend session missing for {operation}")
        return resident_session_backend_domain.build_backend_session_operation_request(
            backend=resident_execution_engine_domain.resident_execution_request_backend(record),
            operation=operation,
            actor=resident_execution_work.request_actor(job),
            cwd=resident_runtime_domain.resident_working_directory(record),
            binding_id=resident_backend.execution_binding_id(record),
            correlation_id=str(job.get("execution_id") or ""),
            backend_route_id=str(
                resident_backend.execution_account(record).get("backend_route_id") or ""
            ),
            runtime_options={
                **resident_execution_engine_domain.resident_execution_runtime_options(record, job),
                "timeout_seconds": resident_domain_common.CODEX_COMPACT_TIMEOUT_SECONDS,
            },
            agent_id=resident_domain_common.record_resident_id(record),
            metadata={"resident_id": resident_domain_common.record_resident_id(record)},
        )

    request = resident_execution_engine_domain.durable_resident_execution_request(
        record,
        job,
        build_request,
    )
    service = execution_port.service()
    actor = str(request.actor or "")
    execution_id = resident_execution_engine_domain.bind_or_resume_resident_execution(
        service,
        request,
        record,
        job,
    )
    snapshot = resident_execution_engine_domain.wait_for_resident_execution(
        service,
        execution_id=execution_id,
        actor=actor,
        resident_id=resident_domain_common.record_resident_id(record),

        persist_messages=False,
        timeout_seconds=resident_domain_common.CODEX_COMPACT_TIMEOUT_SECONDS + 90,
    )
    result = (
        snapshot.get("result")
        if isinstance(snapshot.get("result"), dict)
        else {}
    )
    if str(result.get("status") or snapshot.get("status") or "") != "completed":
        raise resident_domain_common.ResidentExecutionFailed(snapshot, f"{operation} failed")
    return result


def _compact_resident_backend(record: dict[str, Any], job: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Compact the Resident's Provider session; its updated record and what the Provider did."""

    backend = resident_backend.execution_backend(record)
    if "compact" not in AGENT_PROVIDERS[backend].operations:
        raise ValueError("This adapter does not support explicit compaction")
    result = _run_resident_session_operation(
        record,
        job,
        "compact",
    )
    token_usage = (
        result.get("usage")
        if isinstance(result.get("usage"), dict)
        else {}
    )
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    return _with_compacted_context_usage(record, token_usage), str(output.get("message") or "").strip()


def _compact_inherited_resident_context(
    record: dict[str, Any],
    job: dict[str, Any],
    thread: Mapping[str, Any],
    *,
    continuation_id: str,
) -> dict[str, Any]:
    """Import and compact one frozen Fork window before the child can run."""
    from management_portal.execution.accounts.accounts import default_execution_accounts

    backend = resident_backend.execution_backend(record)
    definition = AGENT_PROVIDERS.get(backend)
    if definition is None or not definition.seeded_compaction:
        raise RuntimeError(f"{resident_backend.backend_label(record)} Resident 不支持压缩继承")
    segments = execution_port.frozen_initialization_segments(resident_domain_common.record_resident_id(record))
    if not segments:
        raise RuntimeError("压缩继承缺少冻结的 PostgreSQL 上下文片段")
    actor = resident_execution_work.request_actor(job)
    operation_id = str(job.get('initial_compaction_operation_id') or f"{job['execution_id']}:initial-context-compaction")
    with resident_record_domain.state_lock(resident_domain_common.record_resident_id(record)):
        current = resident_record_domain.find_resident(resident_domain_common.record_resident_id(record))
        saved = resident_execution_work.read(current)
        if not resident_execution_work.matches_continuation(saved, continuation_id):
            raise RuntimeError('初始化工作已变化')
        saved['initial_compaction_operation_id'] = operation_id
        resident_execution_work.write(current, saved)
    from .initialization_credits import synchronize
    synchronize(resident_domain_common.record_resident_id(record), job['execution_id'])
    return resident_session_backend_domain.run_backend_session_operation(
        backend=backend,
        operation="compact",
        actor=actor,
        cwd=resident_runtime_domain.resident_working_directory(record),
        binding_id=resident_backend.execution_binding_id(record),
        backend_route_id=default_execution_accounts().canonical_route(definition.provider,
            thread.get("backend_route_id")
            or record.get("backend_route_id")
        ),
        runtime_options={
            **resident_execution_engine_domain.resident_execution_runtime_options(
                record,
                job,
            ),
            "timeout_seconds": resident_domain_common.CODEX_COMPACT_TIMEOUT_SECONDS,
        },
        operation_id=operation_id,
        agent_id=resident_domain_common.record_resident_id(record),
        metadata={
            "resident_id": resident_domain_common.record_resident_id(record),
            "initial_context_policy": "compact_before_first_turn",
            "fork_context_input": {
                "segments": copy.deepcopy(segments),
            },
        },
    )


@contextmanager
def resident_state_scope(
    resident_id: object,
    operation: str = "",
):
    """Attach Resident request diagnostics without selecting a mutation lock."""

    with invariant_locks.diagnostic_scope(
        f"resident:{str(resident_id or '').strip()}",
        operation,
    ):
        yield


def resident_backend_failure_message(record: dict[str, Any], raw_error: str) -> str:
    return str(raw_error or "").strip()


def complete_bootstrap_codex_session(
    record: dict[str, Any],
    job: dict[str, Any],
    *,
    insert_assistant_message: bool = True,
) -> dict[str, Any]:
    assistant_item, updated = send_to_resident_backend(
        record,
        job,
        persist_messages=insert_assistant_message,
    )
    if not resident_domain_common.protocol_message_text(assistant_item):
        raise RuntimeError(
            "ExecutionService bootstrap completed without a final response"
        )
    record.update(updated)
    current_usage = (
        dict(record.get("last_turn_usage"))
        if isinstance(record.get("last_turn_usage"), dict)
        else {}
    )
    current_usage_at = str(record.get("last_turn_usage_at") or "")
    record.update({
        "session_created_via": "execution_service",
        "session_state": "active",
        "last_error": "",
        "last_turn_usage": current_usage or {},
        "last_turn_usage_at": current_usage_at,
        "updated_at": resident_domain_common.now_iso(),
    })
    record.pop("last_runtime_error", None)
    return record


def runtime_settings_validation_key(record: dict[str, Any]) -> tuple[str, str]:
    """Identify the Provider catalog whose values validate runtime settings."""

    backend = resident_backend.execution_backend(record)
    definition = AGENT_PROVIDERS.get(backend)
    if definition is None:
        return backend, str(record.get("backend_route_id") or "")
    binding = (
        resident_backend.session_record(record)
        if record.get("resident_id")
        else {}
    )
    route = str(
        binding.get("backend_route_id")
        or record.get("backend_route_id")
        or definition.unqualified_route()
    )
    return backend, route


def start_resident_continuation(record: dict, continuation_id: str) -> None:
    resident_execution_work.start(
        record,
        continuation_id,
        run_resident_execution,
    )


def finish_resident_continuation(
    resident_id: str,
) -> None:
    """Release one waiter and re-wake work persisted during its shutdown."""

    should_wake = False
    with resident_record_domain.state_lock(resident_id):
        record = resident_execution_engine_domain.resident_record_for_execution(resident_id)
        record_for_key = record or {
            "resident_id": resident_id,
        }
        if not resident_execution_work.finish_current_thread(record_for_key):
            return
        if not record:
            return
        job = resident_execution_work.read(record)
        # Persisted work remains resumable after the current waiter exits.
        retrying = bool(job.get("finalization_retry"))
        retry_wait = finalization_retry.retry_wait(job)
        should_wake = (
            resident_execution_work.is_active(job)
            and (
                (retrying and retry_wait is not None and retry_wait > 0)
                or (not retrying and not resident_execution_work.is_execution_held(job)
                    and not resident_execution_work.completion_applied(job))
            )
        )
    if should_wake:
        from management_portal.society_service.lifecycle import (
            notify_execution_binding,
        )

        notify_execution_binding(resident_id)


def cancel_resident_execution_for_target(
    resident_id: str,
    actor: str,
    message_id: str,
    *,
    continue_queue: bool = True,
) -> dict:
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后停止")

    # Authorization needs canonical identity, not a Workspace projection. The
    # exact input is rechecked under the command lock and in the DB commit.
    from ..state_store import get_lineage_data_store
    record = resident_record_domain.find_resident_for_admission(resident_id)
    if not record:
        raise KeyError("resident not found")
    held_continuation = ""
    with resident_record_domain.state_lock(resident_id):
        control = dict(resident_execution_work.read_control(resident_id).get("state") or {})
        if str(control.get("user_message_id") or "") != message_id:
            raise ValueError("message is not the active Resident input")
        if resident_execution_work.is_self_stop_request(record, control):
            raise RuntimeError("当前 Resident job 不能停止自己；请从 Portal 外部停止，或等待本轮运行结束")
        if continue_queue and not resident_execution_work.is_execution_held(control) and control.get("operation") != "context_fork_create":
            accepted = get_lineage_data_store().request_resident_execution_stop(
                resident_id, str(control.get("execution_id") or ""), message_id, actor_id, resident_domain_common.now_iso(),
            )
            if accepted:
                from ..lifecycle import notify_execution_cancellation, wake_execution_binding
                notify_execution_cancellation(resident_execution_work.submitted_execution_id(control), str(control.get("actor") or ""))
                invariant_locks.defer_until_state_unlock(lambda: wake_execution_binding(resident_id))
            return {"resident_id": resident_id, "message_id": message_id,
                    "cancelled": False, "cancellation_requested": accepted,
                    "already_terminal": not accepted, "backend_cancelled": False}
    # Withdrawing held inputs/clearing their queue also needs immutable input
    # materialization. Prepare its Workspace before reacquiring the Job lock.
    record = resident_record_domain.find_resident(resident_id)
    with resident_record_domain.state_lock(resident_id):
        if not record:
            raise KeyError("resident not found")
        job = resident_execution_work.read(record)
        if str(job.get("user_message_id") or "") != message_id:
            raise ValueError("message is not the active Resident input")
        if not resident_execution_work.is_active(job):
            return resident_input_queue_domain.resident_operation_result(
                resident_id,
                cancellation_requested=False,
                already_terminal=True,
            )
        if resident_execution_work.is_self_stop_request(record, job):
            raise RuntimeError(
                "当前 Resident job 不能停止自己；请从 Portal 外部停止，或等待本轮运行结束"
            )
        current = job
        cleared_queue: list[dict[str, Any]] = []
        now = resident_domain_common.now_iso()
        if not continue_queue:
            cleared_queue = resident_execution_work.normalized_queue(current)
        current.setdefault("stop_requested_by", actor_id)
        current.setdefault("stop_requested_at", now)
        current["updated_at"] = now
        if resident_execution_work.is_execution_held(current) or (
            current.get("operation") == "context_fork_create"
            and not resident_execution_work.submitted_execution_id(current) and not current.get("continuation_id")
        ):
            if not current.get("continuation_id"):
                current.update(resident_execution_work.continuation_fields(record))
            held_continuation = str(current["continuation_id"])
        if not continue_queue:
            resident_input_queue_domain.withdraw_waiting_inputs(record, current, [item["user_message_id"] for item in cleared_queue], now)
        else:
            resident_execution_work.write(record, current)
        if submitted_id := resident_execution_work.submitted_execution_id(current):
            from ..lifecycle import notify_execution_cancellation
            notify_execution_cancellation(submitted_id, resident_execution_work.request_actor(current))

    if held_continuation:
        try:
            apply_cancelled_continuation(resident_id, held_continuation)
        except Exception as error:
            finalization_retry.record_failure(resident_id, current, error, "cancelled")
            from ..lifecycle import notify_execution_binding
            notify_execution_binding(resident_id)
            return resident_input_queue_domain.resident_operation_result(
                resident_id, cancellation_requested=True, cleared_queue_count=len(cleared_queue),
            )
    return resident_input_queue_domain.resident_operation_result(
        resident_id,
        cancelled=bool(held_continuation),
        cancellation_requested=True,
        cleared_queue_count=len(cleared_queue),
        backend_cancelled=False,
    )


def request_resident_execution_cancellation(
    resident_id: str,
    actor: str,
    message_id: str,
    *,
    continue_queue: bool = True,
) -> dict[str, Any]:
    """Submit cancellation for one exact Resident input."""

    message_id = str(message_id or "").strip()
    if not message_id:
        raise ValueError("message_id required")

    target = resident_record_domain.resolve_resident_admission_target(
        resident_id,
        actor,
        require_visible=True,
    )
    result = cancel_resident_execution_for_target(
        target.resident_id,
        actor,
        message_id,
        continue_queue=continue_queue,
    )
    return dict(result)


def bind_before_execution(record, actor):
    from .execution_storage import queue_input
    from management_portal.execution import execution_lifecycle
    from .settings_contract import stage_runtime_settings
    from management_portal.execution.resident.runtime_settings import merge_settings
    try:
        configured = configuration(record, resident_backend.session_record(record))
    except AccountChoiceRequired as error:
        from ..family.roster import is_operating_role

        if not is_operating_role(record):
            raise
        # Router and Steward retain accepted work until their account is configured.
        raise DefaultAccountUnavailable(str(error)) from error
    candidate = deepcopy(record)
    # The role was configured separately. Resolve no remote model catalog while
    # the execution caller holds this Resident's state lock.
    # Imported/unconfigured Residents can retain the source site's model and
    # effort. Resolve these together with the new account; absent role values
    # mean the new Provider's defaults, never the source account's settings.
    if configured:
        current = resident_runtime_domain.read_resident_runtime_settings(record)
        candidate.update(backend=configured["backend"], backend_route_id=configured["backend_route_id"])
        settings = merge_settings(current,
                                  {"model": "", "reasoning_effort": "", "service_tier": "",
                                   **configured["runtime_settings"]}, backend=configured["backend"], actor=actor, updated_at=resident_domain_common.now_iso())
        stage_runtime_settings(candidate, settings)
    # Commit the Provider and settings together. The ordinary settings writer
    # correctly rejects changing backend before the Resident transition commits.
    def commit(connection):
        job = resident_execution_work.read(candidate)
        retargeted = False
        if resident_execution_work.is_active(job):
            replacement = 'execution-' + secrets.token_hex(12)
            now = resident_domain_common.now_iso()
            retargeted = execution_lifecycle.retarget_preparation(connection,
                    execution_id=job['execution_id'], replacement_execution_id=replacement,
                    agent_id=candidate['resident_id'], actor=resident_execution_work.request_actor(job),
                    provider=resident_backend.execution_provider(candidate), at=now)
        # Check durable admission even when the local submit acknowledgement
        # exists. A submitted placeholder must keep its original Provider.
        if configured:
            resident_record_domain.save_resident_record(candidate, commit_configuration=True)
        if retargeted:
            item = queue_input(job)
            for key in ('actual_sent_prompt', 'prompt_built_at', 'prompt_builder_version', 'runtime_context'):
                item.pop(key, None)
            resident_execution_work.promote_queue_item(job, item,
                resident_execution_work.normalized_queue(job), now, retain_continuation=True)
            job['execution_id'] = replacement
            resident_execution_work.write(candidate, job)
        if configured:
            resident_conversation_stream.get_repository().execution_settings_changed(candidate['resident_id'], settings)

    # This also repairs the unsubmitted placeholder left by earlier versions
    # that saved the first API binding before updating the pending preparation.
    resident_catalog.get_catalog().state_store.database.write(commit)
    record.update(candidate)
