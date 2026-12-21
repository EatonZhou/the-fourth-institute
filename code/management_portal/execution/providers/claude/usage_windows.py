"""Claude subscription window names and plan-specific applicability."""
from ..account_declarations import UsageWindow


WINDOWS = {
    "five_hour": "5 小时",
    "seven_day": "每周",
    "seven_day_opus": "Opus 每周",
    "seven_day_sonnet": "Sonnet 每周",
    # The subscription's weekly allowance for models otherwise billed to usage
    # credits (Fable); when rejected the CLI says "You've reached your Fable limit".
    "seven_day_overage_included": "Fable 每周",
    "overage": "额外用量",
}

_FABLE = "seven_day_overage_included"
_SUMMARY = ("five_hour", "seven_day", _FABLE)


def claude_windows(windows, tier):
    readings = {w.get("id"): w for w in windows}
    plan = str(tier.get("id") or tier.get("name") or "").strip().lower()
    for key in _SUMMARY:
        item = readings.get(key, {"id": key})
        applicable = True
        if key == "five_hour":
            applicable = item.get("remaining_percent") is not None or bool(item.get("resets_at"))
        elif key == _FABLE:
            applicable = key in readings or plan in {"max", "max_5x", "max_20x", "ultra"}
        yield UsageWindow(item, label=WINDOWS[key], weekly=key == "seven_day", applicable=applicable)
    for item in windows:
        if item.get("id") not in _SUMMARY:
            yield UsageWindow(item)
