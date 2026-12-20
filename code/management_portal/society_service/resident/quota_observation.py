"""Determine Resident intake and the next check from a single quota observation."""
from management_portal.execution.accounts.quota import MAX_SAMPLE_AGE_SECONDS, finite_number


def observation_deadline(account, now):
    """Re-read time-sensitive thresholds and credits even if the feed goes quiet."""
    quota = account.get("quota_reserve") or {}
    observed = quota.get("observed_at")
    if not finite_number(observed) or not quota.get("fresh"):
        return None
    age = quota.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS
    deadlines = [observed + age, quota.get("valid_until")]
    if quota.get("credits_active"):
        credits = (quota.get("credits") or {}).get("observed_at")
        if finite_number(credits):
            deadlines.append(credits + age)
    return min((value for value in deadlines if finite_number(value) and value > now), default=None)


def observed_intake(account, now):
    if not account:
        return "open"  # No observation can sustain our automatic Close.
    quota = account.get("quota_reserve") or {}
    threshold = quota.get("close_threshold") or {}
    if quota.get("credits_active") is True:
        return "open"
    if quota.get("used_up") is True:
        return "closed"
    if (account.get("status") not in {"ok", "available"}
            or quota.get("fresh") is not True or quota.get("complete") is not True
            or quota.get("status") not in {"available", "reserved"}
            or not threshold.get("supported") or not finite_number(threshold.get("value"))
            or not finite_number(quota.get("remaining"))):
        return "open"  # An unconfirmed reading can only release our own Close.
    observed = quota.get("observed_at")
    if (not finite_number(observed) or not 0 <= now - observed <= (quota.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS)
            or quota.get("valid_until") is not None and now >= quota["valid_until"]):
        return "open"
    return "closed" if quota["remaining"] < threshold["value"] else "open"
