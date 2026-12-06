"""Reason recorded on a closed intake transition."""


def close_reason(transition_id):
    return 'quota_threshold' if str(transition_id or '').startswith('quota:') else 'manual'


def should_switch_closed_account(record):
    """Apply the same quota-close policy at selection and restart admission."""
    settings = record.get("execution_settings") or {}
    transition = str(record.get("intake_transition_id") or "")
    if record.get("intake_open") is not False or not transition.startswith("quota:"):
        return False
    return settings.get("auto_switch_on_quota") is True and (
        transition.startswith("quota:rejected:")
        or (record.get("family") or {}).get("role") == "steward"
        or settings.get("switch_on_quota_close") is True
    )
