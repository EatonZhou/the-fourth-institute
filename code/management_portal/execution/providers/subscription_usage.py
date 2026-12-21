"""Built-in subscription display policies, bound by each Provider declaration."""
from dataclasses import dataclass
from functools import partial

from .account_declarations import PriceList, SubscriptionUsage, UsageWindow
from .claude.usage_windows import claude_windows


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


def _compact(windows, tier, *, labels):
    readings = {w.get("id"): w for w in windows}
    for key, spec in labels.items():
        # Keep declared placeholders only when at least one reading exists.
        if key not in readings and not (windows and spec.keep_if_partial):
            continue
        item = readings.get(key, {"id": key})
        yield UsageWindow(item, label=spec.label, group=spec.group, weekly=spec.weekly,
                          full_label=item.get("label") or key)
    for item in windows:
        if item.get("id") not in labels:
            yield UsageWindow(item, summary=False)


def _codex_windows(windows, tier):
    for item in windows:
        monthly = item.get("id") == "primary" and item.get("window_duration_mins") == 30 * 24 * 60
        yield UsageWindow(item, label="每月" if monthly else None)


# Dates describe the Portal reference edition, not a subscriber's billing period.
CODEX_USAGE = SubscriptionUsage(
    windows=_codex_windows,
    show_refresh_cards=True,
    prices={
        "global": PriceList(
            "USD", {"plus": 20, "prolite": 100, "pro": 200, "promax": 500},
            "https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers",
        ),
    },
)

CLAUDE_USAGE = SubscriptionUsage(
    windows=claude_windows,
    keep_unreserved_readings=True,
    show_refresh_cards=True,
    prices={
        "global": PriceList(
            "USD", {"pro": 20, "max_5x": 100, "max_20x": 200, "ultra": 200},
            "https://support.claude.com/en/articles/11049741-what-is-the-max-plan",
        ),
    },
)

ANTIGRAVITY_USAGE = SubscriptionUsage(
    windows=partial(_compact, labels=_ANTIGRAVITY),
    show_refresh_cards=True,
    prices={
        "global": PriceList(
            "USD", {"g1-pro-tier": 20, "g1-ultra-lite-tier": 100, "g1-ultra-tier": 200},
            "https://antigravity.google/blog/changes-to-antigravity-plans/",
        ),
    },
)

KIMI_USAGE = SubscriptionUsage(
    windows=partial(_compact, labels=_KIMI),
    show_tier_id=False,
    default_region=None,
    price_tier_fields=("name",),
    prices={
        "REGION_CN": PriceList(
            "CNY", {"andante": 49, "moderato": 99, "allegretto": 199, "allegro": 699,
                    "go": 49, "plus": 99, "pro": 199, "max": 699, "ultra": 1399},
            "https://kimi.com/help/membership/membership-pricing",
        ),
        "REGION_OVERSEA": PriceList(
            "USD", {"moderato": 19, "allegretto": 39, "allegro": 99, "vivace": 199,
                    "plus": 19, "pro": 39, "max": 99, "ultra": 199},
            "https://kimi.ai/help/membership/membership-pricing",
        ),
    },
)
