"""Monthly reference prices for display only. Never used for billing or quota."""
import time

from ..providers.declarations import subscription_usage


def monthly_estimate(provider: str, subscription: dict, *, now: float | None = None) -> dict:
    policy = subscription_usage(provider)
    tier = subscription.get("tier") or {}
    region = subscription.get("region") or policy.default_region
    result = {"status": "unknown", "region": region, "currency": None, "amount": None}
    catalog = policy.prices.get(region)
    if not catalog:
        return result
    result.update(version=catalog.version, source=catalog.source,
                  effective_at=catalog.effective_at, expires_at=catalog.expires_at)
    at = time.time() if now is None else now
    if at < catalog.effective_at or (catalog.expires_at is not None and at >= catalog.expires_at):
        return result
    key = next((tier[field] for field in policy.price_tier_fields if tier.get(field)), None)
    amount = catalog.prices.get(str(key or "").strip().lower())
    if amount is not None:
        result.update(status="estimated", amount=amount, currency=catalog.currency)
    return result
