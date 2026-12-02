"""Durable recovery of failed inputs, independent of the steward's model.

Background session replacement and the coordinator share a bounded retry budget.
Explicit recovery, including a requested session replacement, does not spend it.
Family stewards choose member migrations; the coordinator can migrate a
quota-exhausted steward so supervision does not depend on its own model.
"""
from __future__ import annotations

import time
from typing import Any, Mapping

from management_portal.execution.providers.failures import failure_code, is_egress_block_failure, is_network_failure, is_usage_limit_failure
from . import backend as resident_backend, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, input_checkpoints as resident_input_checkpoints, input_recovery as resident_input_recovery
from ..domain_ports import execution_port, resident_domain_port
from .account_policy import fallback_account, migration_target_options, resident_account

MAX_RECOVERY_ATTEMPTS = 2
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
    jobs = resident_execution_work.read_many(snapshots)
    for snapshot in snapshots:
        resident_id = str(snapshot["resident_id"])
        if (not resident_execution_work.is_active(jobs.get(resident_id, {}))
                or resident_backend.execution_provider(snapshot) != provider):
            continue
        with resident_record_domain.state_lock(resident_id):
            record = resident_record_domain.find_resident(resident_id)
            if not record or resident_backend.execution_provider(record) != provider:
                continue
            job = resident_execution_work.read(record)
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
            resident_input_recovery.requeue(
                resident_id, resident_id, message_id, portal_reason="provider_runtime_update",
            )
            current = resident_record_domain.find_resident(resident_id)
            entry = recovery_entry(current, message_id)
            entry.pop("provider_update", None)
            # Requeue owns the new preparation. Do not overwrite its record
            # with the snapshot taken before it reserved the replacement.
            current["work_recovery"][message_id] = entry
            resident_record_domain.save_resident_record(current)

        resident_catalog.get_catalog().state_store.transaction(resume)
    return 1


def _reconcile_updated_inputs(record):
    """Keep interrupted inputs even when the next queued request has started."""
    from . import record_domain as resident_record_domain
    recovered = 0
    checkpoints = {item["message_id"]: item for item in resident_input_checkpoints.checkpoints(record)}
    repository = resident_conversation_stream.get_repository()
    for message_id, entry in (record.get("work_recovery") or {}).items():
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
                    current["work_recovery"][message_id].pop("provider_update", None)
                    resident_record_domain.save_resident_record(current)
            continue
        if (not entry.get("disabled") and state.get("state") == "failed"
                and resumable_failure):
            recovered += _resume_updated_input(record, {**checkpoint, "input_state": state}, update)
    return recovered


def latest_failed_input(record: Mapping[str, Any]) -> dict[str, Any]:
    """Only the latest round is eligible for automatic restart recovery."""
    entries = resident_input_checkpoints.checkpoints(record)
    if not entries:
        return {}
    entry = entries[-1]
    try:
        state = resident_conversation_stream.get_repository().input_state(
            str(record["resident_id"]), str(entry["message_id"]),
        )
    except KeyError:
        return {}
    return {**entry, "input_state": state} if state.get("state") == "failed" else {}


def recovery_entry(record: Mapping[str, Any], message_id: str) -> dict[str, Any]:
    return dict((record.get("work_recovery") or {}).get(message_id) or {})


def set_recovery_entry(record: dict[str, Any], message_id: str, **values: Any) -> None:
    # Retain counters for every round that can still be requeued.
    retained = {str(e["message_id"]) for e in resident_input_checkpoints.recent_executions(str(record["resident_id"]))} | {message_id}
    job = resident_execution_work.read(record)
    retained.add(str(job.get("user_message_id") or ""))
    retained.update(str(item.get("user_message_id") or "") for item in resident_execution_work.normalized_queue(job))
    ledger = {k: v for k, v in (record.get("work_recovery") or {}).items() if k in retained}
    ledger[message_id] = {**recovery_entry(record, message_id), **values}
    record["work_recovery"] = ledger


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
        resident_input_recovery.requeue(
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


def _recoverable_input(record: Mapping[str, Any], job: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Recover a failed round only after its active execution has settled."""
    job = resident_execution_work.read(record) if job is None else job
    if resident_execution_work.is_active(job):
        return {}
    if not record.get("last_error") and job.get("outcome") != "failed":
        return {}
    return latest_failed_input(record)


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


def reconcile_failed_work(residents: list[dict[str, Any]] | None = None, *, jobs: Mapping[str, Any] | None = None) -> int:
    import logging
    if residents is None:
        from . import catalog as resident_catalog, storage as resident_storage
        catalog = resident_catalog.get_catalog()
        with catalog.state_store.database.read() as connection:
            ids = resident_storage.failed_work_resident_ids(connection, checked_before=time.time() - RECHECK_SECONDS)
            ids = sorted(set(ids) | {row["resident_id"] for row in connection.execute(
                "SELECT resident_id FROM resident_recovery "
                "WHERE jsonb_path_exists(work_recovery_json, '$.*.provider_update')"
            )})
        residents = catalog.get_many(ids)
    if not residents:
        return 0
    changed = 0
    context: dict[str, Any] = {"network": {}, "jobs": resident_execution_work.read_many(residents) if jobs is None else jobs}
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
        # Old pending intents requested a combined switch and replay, which
        # RestartSession rejects before admission. Keep their request identity.
        request = {**payload, "operation": "switch_account"}
        request.pop("resume_failed_input", None)
        try:
            receipt = resident_domain_port.restart_resident_session(
                rid, rid, request, portal_reason="steward_quota_recovery",
            )
        except Exception as error:
            if not resident_domain_port.definitive_migration_failure(error):
                raise
            receipt = {"status": "failed"}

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
            resident_input_recovery.requeue(rid, rid, message_id, portal_reason="steward_quota_recovery",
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

    accounts = context.get("accounts")
    network = context["network"]
    changed = 0
    now = time.time()
    for snapshot in residents:
        resident_id = str(snapshot.get("resident_id") or "")
        if not resident_id or snapshot.get("deleted_at") or family_facade.is_facade(snapshot):
            continue
        if resident_record_domain.lifecycle_operations().pending(resident_id):
            continue
        changed += _reconcile_updated_inputs(snapshot)
        failed = _recoverable_input(snapshot, context.get("jobs", {}).get(resident_id))
        if not failed:
            continue
        message_id = str(failed["message_id"])
        error = failed["input_state"].get("error") or {}
        usage = is_usage_limit_failure(error)
        net = (is_network_failure(error) or is_egress_block_failure(error)
               or failure_code(error) in {"network", "timeout"})
        recovery = recovery_entry(snapshot, message_id)
        if recovery.get("disabled"):
            continue
        if not usage and not net:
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
                    or _recoverable_input(record) != failed):
                continue
            set_recovery_entry(record, message_id, checked_at=now)
            resident_record_domain.save_resident_record(record)
        provider = resident_backend.execution_provider(record)
        binding = resident_backend.session_record(record)
        route = str(binding.get("backend_route_id")
                    or record.get("backend_route_id") or "")
        if usage and not route:
            route = str(resident_backend.execution_account(record, binding).get("backend_route_id") or "")
        can_migrate = (resident_domain_port.auto_migration_enabled(record)
                       and bool(resident_domain_port.reserve_candidate(record)))
        pending = recovery.get("pending_restart")
        settings = record.get("execution_settings") or {}
        policy = [settings.get("auto_switch_on_quota") is True, settings.get("emergency_switch_on_quota") is True,
                  resident_domain_port.auto_migration_priority(record), settings.get("quota_candidate_percent", 15),
                  settings.get("quota_account_order", []), settings.get("model", ""), settings.get("reasoning_effort", "")]
        admitted = pending and (record.get("session_restart") or {}).get("request_id") == pending["idempotency_key"]
        if pending and (not can_migrate or (not admitted and recovery.get("switch_policy") != policy)):
            _commit_switch_result(record, message_id, expected_pending=pending, pending_restart=None)
            pending = None
        if pending:
            changed += int(_restart_quota_recovery(record, message_id, pending))
            continue
        if net:
            key = (provider, route)
            if key not in network:
                network[key] = provider_network_state(provider, route) == "allowed"
            ready = network[key]
        else:
            # A real Provider rejection stays failed until an authorized switch
            # or an explicit retry. An account sample cannot clear that failure.
            ready = False
        if ready:
            with resident_record_domain.state_lock(resident_id):
                current = resident_record_domain.find_resident(resident_id)
                if (not current or latest_failed_input(current).get("message_id") != message_id
                        or not _intake_allows_recovery(current) or resident_execution_work.is_active(resident_execution_work.read(current))):
                    continue
                resident_catalog.get_catalog().state_store.transaction(lambda: resident_input_recovery.requeue(
                    resident_id, resident_id, message_id, portal_reason="environment_recovery",
                    automatic=True,
                ))
            changed += 1
        elif usage and can_migrate:
            explicit = resident_domain_port.quota_switch_policy(record) is True
            switches = int(recovery.get("switch_attempts") or 0)
            receipt = record.get("session_restart") or {}
            if (explicit and receipt.get("request_id") == f"work-recovery:{message_id}:{switches}"
                    and receipt.get("status") in {"failed", "cancelled"}):
                _commit_switch_result(record, message_id, switch_reason="migration_failed")
                continue
            tried = list(recovery.get("tried_accounts") or [])
            if explicit and recovery.get("switch_reason") == "migration_failed":
                # The old combined request was rejected before a receipt
                # existed. Release its unused candidate for one new attempt.
                if (recovery.get("switch_protocol") or not tried
                        or receipt.get("request_id") == f"work-recovery:{message_id}:{switches}"):
                    continue
                tried.pop()
                _commit_switch_result(record, message_id, tried_accounts=tried, switch_reason="", switch_protocol=2)
            if not explicit and switches >= MAX_RECOVERY_ATTEMPTS:
                _notify_steward_blocked(record, message_id, "steward 备用后端切换已失败两次")
                continue
            settings = record.get("execution_settings") or {}
            if accounts is None:
                accounts = list(execution_port.service().accounts().get("accounts") or [])
                context["accounts"] = accounts
            target = fallback_account(accounts or [], provider, route, tried,
                                      include_discovered=settings.get("emergency_switch_on_quota") is True,
                                      priority=resident_domain_port.auto_migration_priority(record),
                                      threshold=settings.get("quota_candidate_percent", 15),
                                      account_order=settings.get("quota_account_order", []),
                                      model=settings.get("model", ""), effort=settings.get("reasoning_effort", ""))
            if not target:
                if explicit:
                    _commit_switch_result(record, message_id, switch_reason="default_backends_unavailable")
                _notify_steward_blocked(record, message_id, "没有符合配置的备用账号或后端")
                continue
            # Reserve the migration intent before starting it. A crash retries
            # the same idempotent RestartSession, not a new initialization.
            try:
                options = migration_target_options(target, provider,
                                                   source_settings=record.get("execution_settings"),
                                                   source_account=resident_account(record, accounts or []))
            except (KeyError, ValueError):
                if not explicit:
                    raise
                _commit_switch_result(record, message_id, switch_reason="migration_failed", switch_protocol=2)
                continue
            payload = {**options, "active_execution_policy": "wait",
                       "operation": "switch_account",
                       "idempotency_key": f"work-recovery:{message_id}:{switches + 1}"}
            with resident_record_domain.state_lock(resident_id):
                current = resident_record_domain.find_resident(resident_id)
                if (not current or _recoverable_input(current) != failed
                        or current.get("execution_settings") != record.get("execution_settings")
                        or not resident_domain_port.auto_migration_enabled(current)
                        or not _intake_allows_recovery(current)):
                    continue
                gate = {"state": "open"}
                previous = resident_domain_port.quota_switch_state(current, execution_gate=gate)
                set_recovery_entry(current, message_id, pending_restart=payload, switch_policy=policy,
                                   switch_execution_id=failed.get("execution_id"),
                                   switch_reason="",
                                   switch_attempts=switches + 1,
                                   tried_accounts=[*tried, str(target["account_id"])])
                resident_record_domain.save_resident_record(current)
            resident_domain_port.publish_quota_switch(current, gate, previous)
            changed += int(_restart_quota_recovery(current, message_id, payload))
    return changed
