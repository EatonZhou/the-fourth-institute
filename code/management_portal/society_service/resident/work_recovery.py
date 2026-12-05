"""Durable recovery of failed inputs, independent of the steward's model.

Background session replacement and the coordinator share a bounded retry budget.
Explicit recovery, including a requested session replacement, does not spend it.
Family stewards choose member migrations; the coordinator can migrate a
quota-exhausted steward so supervision does not depend on its own model.
"""
from __future__ import annotations

from . import recovery_tasks
from .recovery_status import MAX_RECOVERY_ATTEMPTS, latest_failed_input, recovery_entry
import time
from typing import Any, Mapping

from management_portal.execution.providers.failures import failure_code, is_egress_block_failure, is_network_failure
from . import backend as resident_backend, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, input_checkpoints as resident_input_checkpoints
from ..domain_ports import resident_domain_port

RECHECK_SECONDS = 600


def prepare_provider_runtime_update(*, provider: str, update_id: str) -> dict[str, int]:
    """Preserve exact in-flight inputs before their native service is replaced.

    This is maintenance of an accepted execution, not a new user request or
    an environmental retry. The Resident owner keeps the recovery intent in
    its existing per-input ledger; its coordinator resumes interrupted inputs.
    """
    from . import record_domain as resident_record_domain
    if not provider or not update_id:
        raise ValueError("provider and update_id are required")
    prepared = 0
    snapshots = resident_execution_work.pending_records()
    jobs = resident_execution_work.read_many(snapshots, content=False)
    for snapshot in snapshots:
        resident_id = str(snapshot["resident_id"])
        if (not resident_execution_work.is_active(jobs.get(resident_id, {}))
                or resident_backend.execution_provider(snapshot) != provider):
            continue
        with resident_record_domain.state_lock(resident_id):
            record = resident_record_domain.find_resident(resident_id)
            if not record or resident_backend.execution_provider(record) != provider:
                continue
            job = resident_execution_work.read_control(str(record["resident_id"]))["state"]
            execution_id = resident_execution_work.execution_id(job)
            message_id = str(job.get("user_message_id") or "")
            if not execution_id or not message_id or not resident_execution_work.is_active(job) or job.get("operation"):
                continue
            set_recovery_entry(record, message_id, checked_at=0, provider_update={
                "update_id": update_id, "execution_id": execution_id,
            })
            resident_record_domain.save_resident_record(record)
            prepared += 1
    return {"prepared": prepared}


def _resume_updated_input(snapshot, failed, update):
    """Resume this update's original input once, without spending outage retries."""
    from . import catalog as resident_catalog, record_domain as resident_record_domain
    resident_id, message_id = str(snapshot["resident_id"]), str(failed["message_id"])
    with resident_record_domain.state_lock(resident_id):
        current = resident_record_domain.find_resident(resident_id)
        if (not current or not _intake_allows_recovery(current)
                or recovery_entry(current, message_id).get("provider_update") != update):
            return 0
        checkpoint = next((item for item in resident_input_checkpoints.checkpoints(current)
                           if item.get("message_id") == message_id), {})
        state = resident_conversation_stream.get_repository().input_state(resident_id, message_id)
        if checkpoint.get("execution_id") != update["execution_id"] or state.get("state") != "failed":
            return 0

        def resume():
            resident_domain_port.requeue(
                resident_id, resident_id, message_id, portal_reason="provider_runtime_update",
            )
            current = resident_record_domain.find_resident(resident_id)
            recovery_tasks.update(current, message_id, {}, remove=("provider_update",))

        resident_catalog.get_catalog().state_store.transaction(resume)
    return 1


def _reconcile_updated_inputs(record, selected=None):
    """Keep interrupted inputs even when the next queued request has started."""
    from . import record_domain as resident_record_domain
    recovered = 0
    checkpoints = {item["message_id"]: item for item in resident_input_checkpoints.checkpoints(record)}
    repository = resident_conversation_stream.get_repository()
    for message_id, entry in recovery_tasks.entries(record, selected).items():
        if selected and message_id != selected:
            continue
        update = entry.get("provider_update") or {}
        if not update:
            continue
        checkpoint = checkpoints.get(message_id, {})
        try:
            state = repository.input_state(record["resident_id"], message_id)
        except KeyError:
            state = {}
        error = state.get("error") or {}
        resumable_failure = is_network_failure(error) or failure_code(error) in {"network", "timeout", "provider_recovery_exhausted"}
        if (not state or checkpoint.get("execution_id") != update.get("execution_id")
                or state.get("state") in {"completed", "cancelled"}
                or state.get("state") == "failed" and not resumable_failure
                or not _intake_allows_recovery(record)):
            with resident_record_domain.state_lock(record["resident_id"]):
                current = resident_record_domain.find_resident(record["resident_id"])
                if current and recovery_entry(current, message_id).get("provider_update") == update:
                    recovery_tasks.update(current, message_id, {}, remove=("provider_update",))
            continue
        if (not entry.get("disabled") and state.get("state") == "failed"
                and resumable_failure):
            recovered += _resume_updated_input(record, {**checkpoint, "input_state": state}, update)
    return recovered






def set_recovery_entry(record: dict[str, Any], message_id: str, **values: Any) -> None:
    recovery_tasks.update(record, message_id, values)


def resume_after_restart(record: dict[str, Any], restart: dict[str, Any]) -> None:
    message_id = str(restart.get("resume_message_id") or "")
    if not message_id:
        return
    from .mailbox import MailboxConflict
    try:
        state = resident_conversation_stream.get_repository().input_state(str(record["resident_id"]), message_id)
        if state.get("state") != "failed":
            restart["resume_error"] = "原输入已停止、已恢复或已完成，未自动放回"
            return
        resident_domain_port.requeue(
            str(record["resident_id"]), str(record["resident_id"]), message_id,
            portal_reason="session_restart_recovery",
            automatic=bool(restart.get("reason")),
        )
        restart["resumed_message_id"] = message_id
    except (MailboxConflict, KeyError) as error:
        # A concurrent/manual recovery or the retry limit must not undo a
        # successful Provider migration.
        restart["resume_error"] = str(error)


def _intake_allows_recovery(record: Mapping[str, Any]) -> bool:
    from . import state as resident_state
    from . import record_domain as resident_record_domain
    if resident_record_domain.resident_intake_state(dict(record)) == resident_state.INTAKE_OPEN:
        return True
    return False


def _recoverable_input(record: Mapping[str, Any], job: Mapping[str, Any] | None = None, message_id=None) -> dict[str, Any]:
    """Recover a failed round only after its active execution has settled."""
    job = resident_execution_work.read_control(str(record["resident_id"]))["state"] if job is None else job
    if resident_execution_work.is_active(job):
        return {}
    if not message_id and not record.get("last_error") and job.get("outcome") != "failed":
        return {}
    return latest_failed_input(record, message_id)


def _notify_steward_blocked(record: Mapping[str, Any], message_id: str, reason: str) -> None:
    from ..family import facade as family_facade; from ..lineage import human_notifications as lineage_human_notifications
    if not family_facade.is_operating_role(record):
        return
    if recovery_entry(record, message_id).get("owner_notified"):
        return
    from ..family.owners import recovery_recipients
    message = resident_conversation_stream.get_repository().message(str(record["resident_id"]), message_id)
    owners = recovery_recipients(record, message or {})
    if owners:
        lineage_human_notifications.create_notification(
            str(record["lineage_id"]), title=f"请恢复 Family 角色：{record.get('title') or record['resident_id']}",
            message=f"{reason}。原输入 {message_id} 已保留，请处理账号或手动恢复。",
            recipients=owners, severity="error", created_by="portal",
            notification_id=f"work-recovery:{record['resident_id']}:{message_id}",
        )
        from ..outward_messages import message_creator
        message_creator(record, identity=f"work-recovery:{record['resident_id']}:{message_id}",
                        text=f"Family 内部角色 {record.get('title') or record['resident_id']} 无法继续恢复。{reason}。原输入 {message_id} 已保留。")
        from . import record_domain as resident_record_domain
        with resident_record_domain.state_lock(record["resident_id"]):
            current = resident_record_domain.find_resident(record["resident_id"])
            if current:
                set_recovery_entry(current, message_id, owner_notified=True)
                resident_record_domain.save_resident_record(current)


def reconcile_failed_work(residents: list[dict[str, Any]], *, jobs: Mapping[str, Any] | None = None) -> int:
    import logging
    if not residents:
        return 0
    changed = 0
    context: dict[str, Any] = {"network": {}, "jobs": resident_execution_work.read_many(residents, content=False) if jobs is None else jobs}
    for record in residents:
        try:
            changed += _reconcile_failed_work([record], context)
        except Exception:
            # A missing Provider service, malformed input or competing manual
            # recovery must not stop unrelated Residents from being dispatched.
            logging.getLogger(__name__).exception("Failed work recovery deferred for %s", record.get("resident_id"))
    return changed


def _commit_switch_result(record, message_id, *, expected_pending=None, **values):
    from . import record_domain as resident_record_domain
    gate = {"state": "closed", "reason": "quota_used_up"}
    with resident_record_domain.state_lock(record["resident_id"]):
        current = resident_record_domain.find_resident(record["resident_id"])
        if not current or (expected_pending is not None and recovery_entry(current, message_id).get("pending_restart") != expected_pending):
            return
        explicit = resident_domain_port.quota_switch_policy(current) is True
        before = resident_domain_port.quota_switch_state(current, execution_gate=gate) if explicit else {}
        if not explicit:
            values.pop("switch_reason", None)
        set_recovery_entry(current, message_id, **values)
        resident_record_domain.save_resident_record(current)
    if explicit:
        resident_domain_port.publish_quota_switch(current, gate, before)


def _restart_quota_recovery(record, message_id, payload):
    from . import catalog as resident_catalog, record_domain as resident_record_domain

    rid = record["resident_id"]
    request_id = payload["idempotency_key"]
    receipt = record.get("session_restart") or {}
    if receipt.get("request_id") != request_id:
        return False

    if receipt.get("status") in {"failed", "cancelled"}:
        _commit_switch_result(record, message_id, expected_pending=payload, pending_restart=None,
                              switch_reason="migration_failed", switch_protocol=2)
        return False
    if receipt.get("status") != "completed":
        return False

    with resident_record_domain.state_lock(rid):
        current = resident_record_domain.find_resident(rid)
        if not current:
            return False
        entry = recovery_entry(current, message_id)
        if entry.get("pending_restart") != payload:
            return False
        saved = current.get("session_restart") or {}
        if (saved.get("request_id") != request_id or saved.get("status") != "completed"
                or current.get("backend_route_id") != payload["target_account"]
                or resident_backend.execution_provider(current) != payload["target_provider"]):
            _commit_switch_result(current, message_id, expected_pending=payload, pending_restart=None,
                                  switch_reason="migration_failed", switch_protocol=2)
            return False
        failed = _recoverable_input(current)
        if (entry.get("disabled") or not _intake_allows_recovery(current)
                or not resident_domain_port.auto_migration_enabled(current)
                or failed.get("message_id") != message_id
                or (entry.get("switch_execution_id") and failed.get("execution_id") != entry["switch_execution_id"])):
            _commit_switch_result(current, message_id, expected_pending=payload, pending_restart=None)
            return False

        def resume():
            resident_domain_port.requeue(rid, rid, message_id, portal_reason="steward_quota_recovery",
                                           automatic=True)
            updated = resident_record_domain.find_resident(rid)
            set_recovery_entry(updated, message_id, pending_restart=None, switch_reason="")
            resident_record_domain.save_resident_record(updated)

        resident_catalog.get_catalog().state_store.transaction(resume)
    return True


def _reconcile_failed_work(residents: list[dict[str, Any]], context: dict[str, Any]) -> int:
    """Recheck only eligible failed rounds; no model or sleeping worker required."""
    from ..family import facade as family_facade; from . import catalog as resident_catalog
    from . import record_domain as resident_record_domain
    from management_portal.execution.providers.egress import provider_network_state

    network = context["network"]
    changed = 0
    now = time.time()
    for snapshot in residents:
        resident_id = str(snapshot.get("resident_id") or "")
        if not resident_id or family_facade.is_facade(snapshot):
            continue
        if resident_record_domain.lifecycle_operations().pending(resident_id):
            continue
        changed += _reconcile_updated_inputs(snapshot, context.get("message_id"))
        failed = _recoverable_input(snapshot, context.get("jobs", {}).get(resident_id), context.get("message_id"))
        if not failed:
            continue
        message_id = str(failed["message_id"])
        if context.get("message_id") and context["message_id"] != message_id:
            continue
        error = failed["input_state"].get("error") or {}
        net = (is_network_failure(error) or is_egress_block_failure(error)
               or failure_code(error) in {"network", "timeout"})
        recovery = recovery_entry(snapshot, message_id)
        if recovery.get("disabled"):
            continue
        if not net:
            # An imported history switch can still own a receipt. Reconcile it
            # only after its admission is proven by this Resident's restart.
            pending = recovery.get("pending_restart")
            if pending and (snapshot.get("session_restart") or {}).get("request_id") == pending.get("idempotency_key"):
                changed += int(_restart_quota_recovery(snapshot, message_id, pending))
            continue
        checked = float(recovery.get("checked_at") or 0)
        if now - checked < RECHECK_SECONDS:
            continue
        if int(recovery.get("attempts") or 0) >= MAX_RECOVERY_ATTEMPTS:
            _notify_steward_blocked(snapshot, message_id, "同一输入已自动恢复两次，仍然失败")
            continue
        # Recovery respects the independently persisted manual intake gate.
        if not _intake_allows_recovery(snapshot):
            continue
        with resident_record_domain.state_lock(resident_id):
            record = resident_record_domain.find_resident(resident_id)
            if (not record or not _intake_allows_recovery(record)
                    or recovery_entry(record, message_id) != recovery
                    or _recoverable_input(record, message_id=message_id) != failed):
                continue
            set_recovery_entry(record, message_id, checked_at=now)
            resident_record_domain.save_resident_record(record)
        provider = resident_backend.execution_provider(record)
        binding = resident_backend.session_record(record)
        route = str(binding.get("backend_route_id")
                    or record.get("backend_route_id") or "")
        key = (provider, route)
        if key not in network:
            network[key] = provider_network_state(provider, route) == "allowed"
        ready = network[key]
        if ready:
            with resident_record_domain.state_lock(resident_id):
                current = resident_record_domain.find_resident(resident_id)
                if (not current or latest_failed_input(current, message_id).get("message_id") != message_id
                        or not _intake_allows_recovery(current) or resident_execution_work.is_active(resident_execution_work.read_control(current["resident_id"])["state"])):
                    continue
                resident_catalog.get_catalog().state_store.transaction(lambda: resident_domain_port.requeue(
                    resident_id, resident_id, message_id, portal_reason="environment_recovery",
                    automatic=True,
                ))
            changed += 1
    return changed
