"""Ordered display windows derived from a snapshot, independent of scheduling."""
from dataclasses import dataclass

from ..providers.claude_account_usage import WINDOWS as CLAUDE_LABELS


_WEEK = 7 * 24 * 60
_FABLE = "seven_day_overage_included"


@dataclass(frozen=True)
class SummaryWindow:
    label: str
    weekly: bool = False
    group: str | None = None
    keep_if_partial: bool = False


_KIMI = {"limit5h": SummaryWindow("5 小时"), "limit7d": SummaryWindow("每周", weekly=True)}
_ANTIGRAVITY = {
    "Gemini Models/Five Hour Limit Remaining": SummaryWindow("5 小时", keep_if_partial=True),
    "Gemini Models/Weekly Limit Remaining": SummaryWindow("每周", weekly=True, keep_if_partial=True),
    "Claude and GPT models/Five Hour Limit Remaining": SummaryWindow("5 小时", group="其他", keep_if_partial=True),
    "Claude and GPT models/Weekly Limit Remaining": SummaryWindow("每周", group="其他", keep_if_partial=True),
    "Gemini 4 Argon/Gemini 4 Argon Weekly Limit": SummaryWindow("Argon", weekly=True),
}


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


def _readings(account, provider):
    windows = account.get("rate_limits") or []
    reserve = account.get("quota_reserve") or {}
    if (reserve.get("status") != "reserved" or reserve.get("remaining_percent") != 0
            or not all(w.get("stale") for w in windows)):
        return windows
    exhausted = [{"id": w.get("window"), "label": _duration_label(w.get("window_duration_mins")),
                  "remaining_percent": 0, "stale": True, "resets_at": w.get("resets_at"),
                  "window_duration_mins": w.get("window_duration_mins")}
                 for w in reserve.get("windows") or [] if w.get("remaining_percent") == 0]
    if provider == "claude":
        ids = {w["id"] for w in exhausted}
        exhausted.extend(w for w in windows if w.get("id") not in ids)
    return exhausted


def _window(item, *, label=None, group=None, weekly=False, summary=True, applicable=True, full_label=None):
    value = item.get("remaining_percent")
    known = type(value) in (float, int) and 0 <= value <= 100
    minutes = item.get("window_duration_mins")
    return {
        "id": item.get("id"), "label_key": label or item.get("label") or item.get("id") or "额度",
        "group_label_key": group, "full_label": full_label,
        "summary": summary, "applicable": applicable,
        "weekly": minutes == _WEEK if minutes else weekly,
        "status": "known" if known else "unknown", "remaining_percent": value if known else None,
        "resets_at": item.get("resets_at"), "observed_at": item.get("observed_at"),
        "stale": bool(item.get("stale")),
    }


def _claude(windows, tier):
    readings = {w.get("id"): w for w in windows}
    plan = str(tier.get("id") or tier.get("name") or "").strip().lower()
    for key in ("five_hour", "seven_day", _FABLE):
        item = readings.get(key, {"id": key})
        applicable = True
        if key == "five_hour":
            applicable = item.get("remaining_percent") is not None or bool(item.get("resets_at"))
        elif key == _FABLE:
            applicable = key in readings or plan in {"max", "max_5x", "max_20x", "ultra"}
        yield _window(item, label=CLAUDE_LABELS[key], weekly=key == "seven_day", applicable=applicable)
    for item in windows:
        if item.get("id") not in ("five_hour", "seven_day", _FABLE):
            yield _window(item)


def _compact(windows, labels):
    readings = {w.get("id"): w for w in windows}
    for key, spec in labels.items():
        # Partial Antigravity snapshots still show both shared pools.
        if key not in readings and not (windows and spec.keep_if_partial):
            continue
        item = readings.get(key, {"id": key})
        yield _window(item, label=spec.label, group=spec.group, weekly=spec.weekly,
                      full_label=item.get("label") or key)
    for item in windows:
        if item.get("id") not in labels:
            yield _window(item, summary=False)


def quota_windows(account: dict) -> list[dict]:
    provider = account.get("provider")
    windows = _readings(account, provider)
    if provider == "claude":
        return list(_claude(windows, (account.get("subscription") or {}).get("tier") or {}))
    if provider in {"kimi", "antigravity"}:
        return list(_compact(windows, _KIMI if provider == "kimi" else _ANTIGRAVITY))
    return [_window(w, label="每月" if provider == "codex" and w.get("id") == "primary"
                    and w.get("window_duration_mins") == 43200 else None) for w in windows]
