"""Recorded Family role intake and account-switch policy."""
from __future__ import annotations

from management_portal.execution.transport import ExecutionResponseUnknown, ExecutionServiceUnavailable

import logging
from typing import Any, Mapping


from .availability import role_availability as role_availability
from . import roster, storage as family_storage
from ..resident.session_credits import override_enabled
from ..domain_ports import execution_port
from ..resident.account_policy import resident_account, reserve_remaining
from ..resident.execution_gate import ACCOUNT_BLOCK_MESSAGES
from ..state_store import get_lineage_data_store

QUOTA_REASONS = frozenset({"quota_threshold"})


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


def quota_switch_policy(record: dict) -> bool:
    settings = record.get("execution_settings") or {}
    return settings.get("auto_switch_on_quota") is True


def auto_migration_enabled(record: dict) -> bool:
    return quota_switch_policy(record) and not roster.is_facade(record)


def auto_migration_priority(record: dict) -> list[dict]:
    settings = record.get("execution_settings") or {}
    return list(settings.get("quota_model_order") or []) if (quota_switch_policy(record) and settings.get("emergency_switch_on_quota")) else []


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
    with resident_record_domain.state_lock(record["resident_id"], transactional=True):
        current = resident_record_domain.find_resident_canonical(record["resident_id"])
        if not current:
            return record
        policy = resident_record_domain.resident_quota_override(current)
        if policy.get("enabled") is not release["enabled"]:
            current["quota_reserve_override"] = {
                "binding_id": resident_backend.execution_binding_id(current),
                "enabled": release["enabled"],
                "revision": int(policy.get("revision") or 0) + 1,
            }
            resident_record_domain.save_resident_record(current, commit_configuration=True)
    return resident_record_domain.find_resident(record["resident_id"]) or current


def _facade_of(record: Mapping[str, Any]) -> dict[str, Any] | None:
    """The live facade of a Family Resident's Family."""
    from ..resident import record_domain as resident_record_domain
    with get_lineage_data_store().database.read() as connection:
        facade_ids = family_storage.roles_of(connection, record["family"]["family_id"])["facade"]
    facade = resident_record_domain.find_resident(facade_ids[0]) if facade_ids else None
    return facade or None


def _restore_role_intake(record: dict[str, Any]) -> dict[str, Any] | None:
    """Keep internal operating roles open unless their whole Family is paused.

    Reuse the intake transition owner; this never recreates a deleted role,
    requeues a cancelled input or restarts a Session. The roles follow the
    facade's manual quota release, also while the Family is paused.
    """

    from ..resident import record_domain as resident_record_domain
    if not roster.is_operating_role(record):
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
        return record if _intake_allows_recovery(record) else None
    if roster.is_operating_role(record):
        return _restore_role_intake(record)
    family = record.get("family") or {}
    if family.get("role") != "member" or not _intake_allows_recovery(record):
        return None
    with get_lineage_data_store().database.read() as connection:
        facades = family_storage.roles_of(connection, family["family_id"])["facade"]
    facade = resident_record_domain.find_resident(facades[0]) if facades else None
    return record if facade and _intake_allows_recovery(facade) else None


def quota_switch_state(record: dict[str, Any], *, execution_gate: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read policy and the switch receipt only. This projection never probes or starts Execution.

    A quota close keeps the waiting messages queued; the automatic switch is the
    session restart keyed ``switch:<intake transition>`` (resident_quota_intake).
    """
    enabled = auto_migration_enabled(record)
    gate = execution_gate or {}
    result = {"state": "ready" if enabled else "disabled", "reason": "", "message": "",
              "auto_switch_on_quota": enabled}
    if not gate:
        return result
    if blockers := gate.get("account_blockers"):
        account_id = gate.get("account_id") or ""
        if (record.get("session_restart") or {}).get("status") == "accepted":
            return {**result, "state": "switching", "reason": "account_switch_in_progress",
                    "message": "正在切换 AI 后端"}
        message = "、".join(ACCOUNT_BLOCK_MESSAGES[reason] for reason in blockers)
        return {**result, "state": "account_blocked", "reason": blockers[0],
                "account_id": account_id, "message": f"{account_id}：{message}。"}
    if gate.get("state") != "closed" or gate.get("reason") not in QUOTA_REASONS:
        if gate.get("state") != "open":
            result.update(state="unavailable", reason=gate.get("reason") or "quota_unknown")
        return result
    result.update(account_id=gate.get("account_id") or "")
    if not enabled:
        return {**result, "state": "disabled", "reason": "auto_switch_disabled",
                "message": "当前账号可用额度已低于接单阈值。"}
    restart = record.get("session_restart") or {}
    transition = str(record.get("intake_transition_id") or "")
    if not transition or restart.get("request_id") != "switch:" + transition:
        return {**result, "state": "account_blocked", "reason": "quota_threshold",
                "message": "当前账号可用额度已低于接单阈值。"}
    status = restart.get("status")
    if status in {"failed", "cancelled"}:
        return {**result, "state": "manual_required", "reason": "migration_failed",
                "message": "后端切换未完成，排队的消息仍保留，请手动选择"}
    if status == "completed":
        return {**result, "state": "retry_pending", "reason": "quota_switch_completed",
                "message": "已切换账号，排队的消息等待接单开启后执行"}
    if status == "accepted":
        return {**result, "state": "switching", "reason": "quota_switch_in_progress",
                "message": "正在切换 AI 后端"}
    return {**result, "state": "account_blocked", "reason": "quota_threshold",
            "message": "当前账号可用额度已低于接单阈值。"}


def definitive_migration_failure(error: Exception) -> bool:
    from management_portal.hatg.contracts import InstructionError
    return (not error.retryable if isinstance(error, InstructionError)
            else isinstance(error, (KeyError, ValueError, PermissionError)))
