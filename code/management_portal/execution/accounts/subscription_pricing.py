"""Monthly reference prices for display only. Never used for billing or quota."""
from dataclasses import dataclass
from datetime import datetime, timezone
import time


@dataclass(frozen=True)
class PriceList:
    currency: str
    prices: dict[str, int]
    source: str
    version: str = "2026-11-14"
    effective_at: int = int(datetime(2026, 11, 14, tzinfo=timezone.utc).timestamp())
    expires_at: int | None = None


# Dates describe the Portal reference edition, not a subscriber's billing period.
_PRICES = {
    ("codex", "global"): PriceList("USD", {"plus": 20, "prolite": 100, "pro": 200, "promax": 500},
                                  "https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers"),
    ("claude", "global"): PriceList("USD", {"pro": 20, "max_5x": 100, "max_20x": 200, "ultra": 200},
                                   "https://support.claude.com/en/articles/11049741-what-is-the-max-plan"),
    ("antigravity", "global"): PriceList(
        "USD", {"g1-pro-tier": 20, "g1-ultra-lite-tier": 100, "g1-ultra-tier": 200},
        "https://antigravity.google/blog/changes-to-antigravity-plans/"),
    ("kimi", "REGION_CN"): PriceList(
        "CNY", {"andante": 49, "moderato": 99, "allegretto": 199, "allegro": 699,
                "go": 49, "plus": 99, "pro": 199, "max": 699, "ultra": 1399},
        "https://kimi.com/help/membership/membership-pricing"),
    ("kimi", "REGION_OVERSEA"): PriceList(
        "USD", {"moderato": 19, "allegretto": 39, "allegro": 99, "vivace": 199,
                "plus": 19, "pro": 39, "max": 99, "ultra": 199},
        "https://kimi.ai/help/membership/membership-pricing"),
}


def monthly_estimate(provider: str, subscription: dict, *, now: float | None = None) -> dict:
    tier = subscription.get("tier") or {}
    region = subscription.get("region") or (None if provider == "kimi" else "global")
    key = tier.get("name") if provider == "kimi" else tier.get("id") or tier.get("name")
    result = {"status": "unknown", "region": region, "currency": None, "amount": None}
    catalog = _PRICES.get((provider, region))
    if not catalog:
        return result
    result.update(version=catalog.version, source=catalog.source,
                  effective_at=catalog.effective_at, expires_at=catalog.expires_at)
    at = time.time() if now is None else now
    if at < catalog.effective_at or (catalog.expires_at is not None and at >= catalog.expires_at):
        return result
    amount = catalog.prices.get(str(key or "").strip().lower())
    if amount is not None:
        result.update(status="estimated", amount=amount, currency=catalog.currency)
    return result
