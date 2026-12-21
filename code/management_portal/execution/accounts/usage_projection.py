"""Ordered display windows derived from a snapshot, independent of scheduling."""
from ..providers.account_declarations import UsageWindow
from ..providers.declarations import subscription_usage


_WEEK = 7 * 24 * 60


def _duration_label(minutes):
    if minutes == 30 * 24 * 60:
        return "每月"
    if minutes == _WEEK:
        return "Weekly"
    if type(minutes) not in (int, float) or minutes <= 0:
        return "额度"
    for unit, divisor in (("d", 1440), ("h", 60), ("m", 1)):
        if minutes % divisor == 0:
            return f"{minutes / divisor:g}{unit}"
    return "额度"


def _readings(account, *, keep_unreserved_readings):
    windows = account.get("rate_limits") or []
    reserve = account.get("quota_reserve") or {}
    if (reserve.get("status") != "reserved" or reserve.get("remaining_percent") != 0
            or not all(w.get("stale") for w in windows)):
        return windows
    exhausted = [{"id": w.get("window"), "label": _duration_label(w.get("window_duration_mins")),
                  "remaining_percent": 0, "stale": True, "resets_at": w.get("resets_at"),
                  "window_duration_mins": w.get("window_duration_mins")}
                 for w in reserve.get("windows") or [] if w.get("remaining_percent") == 0]
    if keep_unreserved_readings:
        ids = {w["id"] for w in exhausted}
        exhausted.extend(w for w in windows if w.get("id") not in ids)
    return exhausted


def _window(window: UsageWindow):
    item = window.item
    value = item.get("remaining_percent")
    known = type(value) in (float, int) and 0 <= value <= 100
    minutes = item.get("window_duration_mins")
    return {
        "id": item.get("id"), "label_key": window.label or item.get("label") or item.get("id") or "额度",
        "group_label_key": window.group, "full_label": window.full_label,
        "summary": window.summary, "applicable": window.applicable,
        "weekly": minutes == _WEEK if minutes else window.weekly,
        "status": "known" if known else "unknown", "remaining_percent": value if known else None,
        "resets_at": item.get("resets_at"), "observed_at": item.get("observed_at"),
        "stale": bool(item.get("stale")),
    }


def quota_windows(account: dict) -> list[dict]:
    policy = subscription_usage(account.get("provider"))
    readings = _readings(account, keep_unreserved_readings=policy.keep_unreserved_readings)
    tier = (account.get("subscription") or {}).get("tier") or {}
    return [_window(window) for window in policy.windows(readings, tier)]
