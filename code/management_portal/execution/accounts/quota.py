"""Shared quota freshness and Close policy for all execution accounts."""
import math
import re
import time
from typing import Any

from ..contracts import BINDING_RE
from ..quota_reset_time import reset_epoch_seconds
from .selection import available
from ..providers.declarations import DECLARATIONS

RESERVE_PERCENT = 2.0
POLL_SECONDS = 15.0
MAX_SAMPLE_AGE_SECONDS = 60.0


def install_resident_quota_signal(connection):
    """Wake sleeping claims after the Resident-owned policies commit."""
    from management_common.portal.database import _database_schema
    from ..scheduler.channels import SCHEDULER_CHANGE_CHANNEL

    society = f'"{_database_schema("society")}"'
    channel_value = _database_schema("execution_runtime") + ":claim,control"
    connection.execute(f"""
        CREATE OR REPLACE FUNCTION {society}.notify_resident_quota_policy()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_notify('{SCHEDULER_CHANGE_CHANNEL}', '{channel_value}');
            RETURN NULL;
        END $$""")
    connection.execute(f"""
        CREATE OR REPLACE TRIGGER resident_quota_policy_changed
        AFTER UPDATE OF quota_reserve_override_json,credits_preparation_policy ON {society}.residents
        FOR EACH ROW WHEN (OLD.quota_reserve_override_json IS DISTINCT FROM NEW.quota_reserve_override_json
                        OR OLD.credits_preparation_policy IS DISTINCT FROM NEW.credits_preparation_policy)
        EXECUTE FUNCTION {society}.notify_resident_quota_policy()""")


def normalize_quota_override(policy: Any) -> dict[str, Any]:
    """The binding-scoped control state, without duplicated audit metadata."""
    if not isinstance(policy, dict) or set(policy) not in (
        {"binding_id", "revision", "enabled"},
        {"binding_id", "revision", "enabled", "credits_scope"},
        {"binding_id", "revision", "enabled", "threshold_scope"},
    ):
        raise ValueError("quota policy requires only binding_id, revision and enabled")
    binding_id = policy["binding_id"]
    if not isinstance(binding_id, str) or not BINDING_RE.fullmatch(binding_id):
        raise ValueError("quota policy requires a valid binding_id")
    if type(policy["revision"]) is not int or policy["revision"] < 1 or type(policy["enabled"]) is not bool:
        raise ValueError("quota policy requires a positive revision and boolean enabled")
    if "credits_scope" in policy:
        return {**policy, "credits_scope": normalize_credits_scope(policy["credits_scope"])}
    if "threshold_scope" in policy:
        scope = policy["threshold_scope"]
        if (not isinstance(scope, dict) or set(scope) != {"account_id", "valid_until"}
                or not isinstance(scope["account_id"], str) or not scope["account_id"].strip()
                or scope["valid_until"] is not None and not finite_number(scope["valid_until"])):
            raise ValueError("invalid threshold_scope")
    return dict(policy)


def threshold_release_applies(policy, account_id, quota, now):
    """A human reopening only covers the current low period on this account."""
    scope = policy.get("threshold_scope") or {}
    end = scope.get("valid_until")
    threshold = quota.get("close_threshold") or {}
    return (policy.get("enabled") is True and bool(account_id) and scope.get("account_id") == account_id
            and (end is None or now < end) and not quota.get("used_up")
            and not quota.get("credits_active") and quota.get("fresh") is True
            and quota.get("complete") is True and finite_number(quota.get("remaining"))
            and threshold.get("supported") and finite_number(threshold.get("value"))
            and threshold["value"] > 0 and quota["remaining"] < threshold["value"])


def normalize_credits_scope(scope):
    if not isinstance(scope, dict):
        raise ValueError("credits_scope must be an account and operation scoped authorization")
    keys = set(scope)
    base = {"account_id", "operation_id"}
    if keys not in (base | {"execution_id"}, base | {"provider_session_ref"}):
        raise ValueError("credits_scope requires exactly one execution or Provider session")
    if any(not isinstance(value, str) or not value.strip() for value in scope.values()):
        raise ValueError("credits_scope identities must be nonempty strings")
    return dict(scope)


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def model_quota_recovered(account, model, *, rejected_at, now):
    """A native pool reading can release a rejection, never set an account-wide threshold."""
    if (account.get("provider") != "antigravity" or account.get("quota_reserve")
            or not rejected_at or not available(account) or account.get("status") != "ok"):
        return False
    # Antigravity reports independent model pools. A named subpool such as
    # Gemini 4 Argon takes precedence over the general Gemini bucket.
    def words(value):
        return re.findall(r"[a-z0-9]+", str(value or "").lower())

    tokens = words(model)
    if not tokens:
        return False
    pools = {}
    for window in account.get("rate_limits") or []:
        if isinstance(window, dict) and window.get("quota_group"):
            group = tuple(words(window["quota_group"]))
            pools.setdefault(group, []).append(window)
    group = max((key for key in pools if len(key) > 1 and list(key) == tokens[:len(key)]),
                key=len, default=None)
    if not group:
        if tokens[0] == "gemini":
            group = ("gemini", "models")
        elif tokens[0] in {"claude", "gpt"}:
            group = ("claude", "and", "gpt", "models")
    windows = pools.get(group)
    if not windows:
        return False
    for window in windows:
        observed = reset_epoch_seconds(window.get("observed_at"))
        remaining = window.get("remaining_percent")
        reset = reset_epoch_seconds(window.get("resets_at"))
        if (window.get("stale") or not observed or not rejected_at < observed <= now
                or not finite_number(remaining) or not 0 < remaining <= 100
                or (window.get("resets_at") is not None and (not reset or reset <= now))):
            return False
    return True


def close_threshold(account, sample, setting=None):
    metric = "percent" if account.quota_policy == "reserve" else "balance"
    setting = setting or {}
    observed_unit = "%" if metric == "percent" else str(sample.get("currency") or "")
    # A reading without a currency keeps the configured threshold: an
    # unavailable balance is unknown, not a disabled (zero) threshold.
    unit = observed_unit or str(setting.get("unit") or "")
    default = RESERVE_PERCENT if metric == "percent" else 0.0
    value = setting.get("value", default) if setting.get("unit", unit) == unit else default
    return {"metric": metric, "unit": unit, "value": value, "supported": bool(observed_unit)}


def validate_threshold(value, expected):
    if not isinstance(value, dict) or not finite_number(value.get("value")):
        raise ValueError("Close threshold must be a finite number")
    if not expected["supported"] or value.get("unit") != expected["unit"]:
        raise ValueError("Close threshold unit is unavailable or does not match this account")
    amount = value["value"]
    if amount < 0 or (expected["metric"] == "percent" and amount > 100):
        raise ValueError("Close threshold must be nonnegative and percentages cannot exceed 100")
    return {**expected, "value": amount}


def supports_credits(account) -> bool:
    return bool(account and account.kind == "subscription_login"
                and (definition := DECLARATIONS.get(account.provider)) and definition.paid_session_credits)


def credits_available(quota, *, now=None, max_age=MAX_SAMPLE_AGE_SECONDS):
    """One authenticated, fresh credit reading for account and Session consent."""
    reading = quota.get("credits") or {}
    observed = reading.get("observed_at")
    now = time.time() if now is None else now
    return bool(
        reading.get("authenticated") is True and reading.get("stale") is not True
        and finite_number(observed) and 0 <= now - observed <= max_age
        and reading.get("has_credits") is True
        and (reading.get("unlimited") is True
             or (finite_number(reading.get("balance")) and reading["balance"] > 0))
    )


def quota_state(sample: dict[str, Any], *, now: float, threshold=None,
                allow_credits=False, credits_supported=False) -> dict[str, Any]:
    threshold = threshold or {"metric": "percent", "unit": "%", "value": RESERVE_PERCENT, "supported": True}
    metric = threshold["metric"]
    remaining = sample.get("remaining_percent" if metric == "percent" else "remaining_balance")
    max_age = float(sample.get("max_age_seconds") or MAX_SAMPLE_AGE_SECONDS)
    fresh = (0 <= now - float(sample.get("observed_at") or 0) <= max_age
             and (sample.get("valid_until") is None or now < float(sample["valid_until"])))
    status = sample.get("status", "unknown")
    threshold_enabled = threshold["value"] != 0
    # Keep native exhaustion separate from the explicit account billing policy.
    used_up = metric == "percent" and (sample.get("exhausted") is True or (finite_number(remaining) and remaining <= 0))
    if used_up and (fresh or status == "reserved"):
        status = "reserved"
    elif not threshold_enabled:
        # Availability here is Portal admission policy, not a claim of a fresh
        # provider balance. Zero disables the threshold, also for holds it set earlier.
        status = "available"
    elif fresh and finite_number(remaining) and threshold["supported"]:
        status = "reserved" if remaining <= threshold["value"] else "available" if sample.get("complete", status != "unknown") else "unknown"
    elif not fresh and status != "reserved":
        status = "unknown"
    credits_active = bool(credits_supported and allow_credits and fresh and used_up and status == "reserved"
                          and credits_available(sample, now=now, max_age=max_age))
    return {**sample, "status": status, "remaining": remaining, "fresh": fresh, "close_threshold": threshold,
            "allow_credits": bool(allow_credits), "credits_supported": bool(credits_supported),
            "credits_active": credits_active,
            "threshold_enabled": threshold_enabled, "used_up": used_up and status == "reserved",
            "reserve_percent": threshold["value"] if metric == "percent" else None}
