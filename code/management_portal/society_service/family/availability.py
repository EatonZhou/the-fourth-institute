"""Read Family intake and lifecycle facts for relay admission and role display."""
from __future__ import annotations

from ..resident import backend, record_domain, recovery_status
from ..resident.default_backend import (
    DefaultAccountUnavailable, awaits_account_choice, configuration, has_session_binding,
    personal_assistant_default,
)


def availability_reason(record, *, operating_role, execution_gate=None):
    """Return the stable relay reason, its display text and the recorded intake."""
    if not record:
        return "member_unavailable", "成员不存在", ""
    intake = record_domain.resident_intake_state(record)
    if intake != "open":
        return "intake_closed", "接单已关闭", intake
    if operating_role:
        if awaits_account_choice(record) and not (execution_gate or {}).get("account_id"):
            binding = backend.session_record(record)
            if not has_session_binding(binding):
                if not personal_assistant_default(record):
                    return "account_unconfigured", "尚未配置执行账号，原任务已保留", intake
                try:
                    configuration(record, binding)
                except DefaultAccountUnavailable:
                    return "account_unconfigured", "暂无可用的 Codex 订阅账号，请检查账号配置和使用权限，原任务已保留", intake
        failed = recovery_status.latest_failed_input(record)
        if failed:
            recovery = recovery_status.recovery_entry(record, failed["message_id"])
            if not recovery.get("disabled") and (recovery.get("owner_notified") or recovery.get("attempts", 0) >= recovery_status.MAX_RECOVERY_ATTEMPTS):
                detail = "已通知 Family 创建人" if recovery.get("owner_notified") else "等待恢复"
                return "recovery_failed", "自动恢复未成功，" + detail, intake
    return "", "", intake


def role_availability(record, *, execution_gate=None):
    reason, text, intake = availability_reason(record, operating_role=True, execution_gate=execution_gate)
    status = "paused" if reason == "intake_closed" else "unavailable" if reason else "available"
    return {"status": status, "reason": text, "intake": intake}
