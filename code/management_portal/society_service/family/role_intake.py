"""Recorded Family role intake and account-switch policy."""
from __future__ import annotations

from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable

import logging
from typing import Any, Mapping


from . import facade as family_facade, storage as family_storage; from ..resident import execution_work as resident_execution_work
from ..resident.session_credits import override_enabled
from ..domain_ports import execution_port
from ..resident.account_policy import resident_account, reserve_remaining
from ..state_store import get_lineage_data_store

NO_DEFAULT_BACKEND = "暂无符合此 Resident 换号条件的账号，等待可用账号或手动选择。"
QUOTA_REASONS = frozenset({"quota_used_up", "quota_reserved"})


def admission_diagnostics(record: dict[str, Any]) -> dict[str, Any]:
    """Read reserve gate facts only; never refresh accounts or advance migration."""
    from ..resident.default_backend import selection_mode

    result = {
        "auto_migration_enabled": auto_migration_enabled(record),
        "selection_mode": selection_mode(record),
        "account_found": "unknown", "reserve_remaining": "unknown",
        "quota_fresh": "unknown", "override_enabled": override_enabled(record),
    }
    try:
        accounts = execution_port.service().accounts().get("accounts") or []
    except (ExecutionServiceUnavailable, ExecutionResponseUnknown, TimeoutError) as exc:
        if isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError):
            reason = "timeout"
        elif isinstance(exc, ExecutionServiceUnavailable):
            reason = "unavailable"
        else:
            reason = "response_unknown"
        logging.getLogger(__name__).warning("Reserve diagnostics account read failed: %s", reason)
        return result
    except Exception as exc:
        logging.getLogger(__name__).error("Reserve diagnostics account read raised %s", type(exc).__name__)
        return result
    account = resident_account(record, accounts)
    result["account_found"] = bool(account)
    if account:
        remaining = reserve_remaining(account)
        result.update(
            reserve_remaining=remaining if remaining is not None else "unknown",
            quota_fresh=((account.get("quota_reserve") or {}).get("fresh") is True),
        )
    return result


def role_availability(record: dict[str, Any], *, execution_gate: dict[str, Any] | None = None) -> dict[str, Any]:
    from ..resident import record_domain as resident_record_domain
    intake = resident_record_domain.resident_intake_state(record)
    if intake != "open":
        return {"status": "paused", "reason": "接单已关闭", "intake": intake}
    from ..resident.default_backend import awaits_account_choice, has_session_binding
    if awaits_account_choice(record) and not (execution_gate or {}).get("account_id"):
        from ..resident import backend as resident_backend
        if not has_session_binding(resident_backend.session_record(record)):
            return {"status": "unavailable", "reason": "尚未配置执行账号，原任务已保留", "intake": intake}
    from ..resident.work_recovery import latest_failed_input, recovery_entry
    failed = latest_failed_input(record)
    if failed:
        recovery = recovery_entry(record, failed.get("message_id", ""))
        if not recovery.get("disabled") and (recovery.get("owner_notified") or recovery.get("attempts", 0) >= 2):
            reason = "自动恢复未成功" + ("，已通知 Family 创建人" if recovery.get("owner_notified") else "，等待恢复")
            return {"status": "unavailable", "reason": reason, "intake": intake}
    return {"status": "available", "reason": "", "intake": intake}


def quota_switch_policy(record: dict) -> bool:
    settings = record.get("execution_settings") or {}
    return settings.get("auto_switch_on_quota") is True or settings.get("emergency_switch_on_quota") is True


def auto_migration_enabled(record: dict) -> bool:
    return quota_switch_policy(record) and not record.get("deleted_at") and not family_facade.is_facade(record)


def auto_migration_priority(record: dict) -> list[str]:
    settings = record.get("execution_settings") or {}
    return list(settings.get("emergency_switch_order") or []) if settings.get("emergency_switch_on_quota") else []


def _follow_facade_quota_release(record: dict[str, Any], facade: dict[str, Any]) -> dict[str, Any]:
    """Router and Steward share the facade's manual quota release.

    A person releases a Family on its facade; the roles that actually run for
    it then keep working on the used-up account's credits like the facade
    would. The role keeps its own binding and revision so the Execution
    contract (binding_id, revision, enabled) is unchanged; a facade without a
    release leaves the role's own setting alone.
    """
    from ..resident import backend as resident_backend, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain
    release = resident_record_domain.resident_quota_override(facade)
    if not release or release.get("credits_scope") or resident_record_domain.resident_quota_override(record).get("enabled") is release["enabled"]:
        return record
    with resident_record_domain.state_lock(record["resident_id"]):
        current = resident_record_domain.find_resident_canonical(record["resident_id"])
        if not current or current.get("deleted_at"):
            return record
        policy = resident_record_domain.resident_quota_override(current)
        if policy.get("enabled") is not release["enabled"]:
            current["quota_reserve_override"] = {
                "binding_id": resident_backend.execution_binding_id(current),
                "enabled": release["enabled"],
                "revision": int(policy.get("revision") or 0) + 1,
            }
            resident_record_domain.save_resident_record(current, commit_configuration=True)
    resident_input_queue_domain.sync_resident_quota_overrides([current])
    return resident_record_domain.find_resident(record["resident_id"]) or current


def _facade_of(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """The live facade of a Family Resident's Family."""
    from ..resident import record_domain as resident_record_domain
    with get_lineage_data_store().database.read() as connection:
        facade_ids = family_storage.roles_of(connection, record["family"]["family_id"])["facade"]
    facade = resident_record_domain.find_resident(facade_ids[0]) if facade_ids else None
    return facade if facade and not facade.get("deleted_at") else None


def _restore_role_intake(record: dict[str, Any]) -> dict[str, Any] | None:
    """Keep internal operating roles open unless their whole Family is paused.

    Reuse the intake transition owner; this never recreates a deleted role,
    requeues a cancelled input or restarts a Session. The roles follow the
    facade's manual quota release, also while the Family is paused.
    """

    from ..resident import record_domain as resident_record_domain
    if not family_facade.is_operating_role(record) or record.get("deleted_at"):
        return None
    facade = _facade_of(record)
    if not facade:
        return None
    record = _follow_facade_quota_release(record, facade)
    if resident_record_domain.resident_intake_state(facade) != "open":
        return None
    if resident_record_domain.resident_intake_state(record) != "open":
        return None
    return record


def reserve_candidate(record: dict[str, Any]) -> dict[str, Any] | None:
    """Use the recorded Resident and Family intake for recovery."""
    from ..resident import record_domain as resident_record_domain
    from ..resident.work_recovery import _intake_allows_recovery
    if not record.get("family") and quota_switch_policy(record):
        return record if not record.get("deleted_at") and _intake_allows_recovery(record) else None
    if family_facade.is_operating_role(record):
        return _restore_role_intake(record)
    family = record.get("family") or {}
    if family.get("role") != "member" or record.get("deleted_at") or not _intake_allows_recovery(record):
        return None
    with get_lineage_data_store().database.read() as connection:
        facades = family_storage.roles_of(connection, family["family_id"])["facade"]
    facade = resident_record_domain.find_resident(facades[0]) if facades else None
    return record if facade and not facade.get("deleted_at") and _intake_allows_recovery(facade) else None


def quota_switch_state(record: dict[str, Any], *, execution_gate: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read policy/receipts only. This projection never probes or starts Execution."""
    enabled = auto_migration_enabled(record)
    gate = execution_gate or {}
    result = {"state": "ready" if enabled else "disabled", "reason": "", "message": "",
              "auto_switch_on_quota": enabled}
    if not gate:
        return result
    if gate.get("state") == "open":
        return result
    if gate.get("state") != "closed" or gate.get("reason") not in QUOTA_REASONS:
        if gate.get("state") != "open":
            result.update(state="unavailable", reason=gate.get("reason") or "quota_unknown")
        return result
    if not enabled:
        return {**result, "state": "disabled", "reason": "auto_switch_disabled",
                "message": "当前帐号额度不可用，请手动选择 AI 后端"}
    restart = record.get("session_restart") or {}
    from ..resident.work_recovery import latest_failed_input, recovery_entry
    from management_portal.execution.providers.failures import is_usage_limit_failure
    failed = latest_failed_input(record)
    job = resident_execution_work.read(record)
    if (resident_execution_work.is_active(job) and job.get("user_message_id")
            and job["user_message_id"] != failed.get("message_id")):
        failed = {}  # A previous failed round does not govern a newly accepted message.
    recovery = recovery_entry(record, failed.get("message_id", "")) if failed else {}
    if failed and not recovery.get("disabled") and is_usage_limit_failure((failed.get("input_state") or {}).get("error") or {}):
        request_id = f"work-recovery:{failed['message_id']}:{recovery.get('switch_attempts', 0)}"
        recovering = request_id == restart.get("request_id")
        reason = recovery.get("switch_reason") or (
            "migration_failed" if ((recovering and restart.get("status") in {"failed", "cancelled"})
                                   or recovery.get("attempts", 0) >= 2) else "")
        if reason:
            return {**result, "state": "manual_required", "reason": reason,
                    "message": NO_DEFAULT_BACKEND if reason == "default_backends_unavailable" else
                               "后端切换未完成，原消息和会话已保留，请手动选择"}
        if recovery.get("pending_restart") or (recovering and restart.get("status") == "accepted"):
            return {**result, "state": "switching", "reason": "quota_switch_in_progress",
                    "message": "正在保留上下文并切换可用后端"}
    return result


def _publish_quota_switch(record: dict[str, Any], gate: Mapping[str, Any], previous: Mapping[str, Any]) -> dict[str, Any]:
    from ..resident.conversation_stream import get_repository
    from ..resident.conversation_records import STATE_CHANGED
    current = quota_switch_state(record, execution_gate=gate)
    if current == previous:
        return current
    repository = get_repository()
    rid = record["resident_id"]
    # Controls are hydrated on read. Notify a change without inventing a work
    # phase, modifying the input, or storing a duplicate controls projection.
    state = repository.published_state(rid)
    get_lineage_data_store().database.write(lambda connection: repository.events.record_event(
        connection, rid, STATE_CHANGED, {"state": state}))
    return current


def definitive_migration_failure(error: Exception) -> bool:
    from management_portal.hatg.contracts import InstructionError
    return (not error.retryable if isinstance(error, InstructionError)
            else isinstance(error, (KeyError, ValueError, PermissionError)))
