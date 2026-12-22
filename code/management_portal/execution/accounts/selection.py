"""One account-selection policy for new sessions and quota recovery.

Registration supplies identity; AccountMonitor supplies observations. Selection
never refreshes credentials, spends credits, or changes a session binding.
"""
from __future__ import annotations

import math
from typing import Any, Mapping


from .selection_contract import mode  # public policy surface


def available(account: Mapping[str, Any]) -> bool:
    """Separate permission to use an account from measurable quota headroom."""
    if account.get("enabled") is False:
        return False
    if account.get("kind") == "subscription_login" and account.get("login_state") in {"logged_out", "login_expired"}:
        return False
    return True


def compatible(account: Mapping[str, Any], source: Mapping[str, Any]) -> bool:
    if account.get("provider") != source.get("provider") or account.get("kind") != source.get("kind"):
        return False
    # A paid API is an explicit billing boundary, even when two APIs expose the
    # same model. Wrappers of that API are also distinct backends.
    if account.get("kind") == "subscription_login":
        return True
    scope = account.get("billing_account_id") or (account.get("config") or {}).get("api_id")
    source_scope = source.get("billing_account_id") or (source.get("config") or {}).get("api_id")
    return scope == source_scope and (account.get("kind") != "api_profile" or bool(scope))


def _percent(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100


def _quota_rank(account: Mapping[str, Any]) -> tuple[int, float] | None:
    """None excludes a subscription from automatic selection, never from manual use."""
    if account.get("kind") != "subscription_login":
        return (0, 0)
    quota = account.get("quota_reserve") or {}
    if quota.get("credits_active") is True:
        return (2, 0)  # Already authorized; never prefer credits to subscription usage.
    if quota.get("used_up") is True or quota.get("status") == "reserved":
        return None
    if quota.get("fresh") is not True:
        return (1, 0)
    remaining = quota.get("remaining", quota.get("remaining_percent"))
    windows = [w.get("remaining_percent") if not w.get("stale") else None
               for w in quota.get("windows") or ()]
    readings = [value for value in [remaining, *windows] if _percent(value)]
    if quota.get("exhausted") is True or 0 in readings:
        return None
    if (not readings or quota.get("complete") is False or not all(map(_percent, windows))
            or quota.get("status") not in (None, "available")):
        return (1, 0)
    left = min(readings)
    threshold = (quota.get("close_threshold") or {}).get("value")
    if _percent(threshold) and left <= threshold:
        return None
    return (0, -left)


def candidates(accounts: list[dict], source: Mapping[str, Any], *, model: str = "",
               effort: str = "", current: str = "", excluded=()) -> list[dict]:
    eligible = []
    for account in accounts:
        if not compatible(account, source) or account.get("account_id") in excluded:
            continue
        if not available(account):
            continue
        catalog = account.get("selection_catalog") or {}
        if catalog.get("fresh") is True:
            if model and model not in catalog.get("models", []):
                continue
            if effort and effort not in (catalog.get("efforts_by_model") or {}).get(model, []):
                continue
        quota = _quota_rank(account)
        if quota is None:
            continue
        load = account_load(account)
        rank = (account["account_id"] != current, quota[0], load >= 1, quota[1], load, account["account_id"])
        eligible.append((rank, account))
    return [account for _, account in sorted(eligible, key=lambda item: item[0])]


def account_load(account):
    occupied = account.get("active_count", 0) + account.get("queued_count", 0)
    return occupied / max(1, account.get("max_concurrency") or 1)


def _available_rank(account: Mapping[str, Any]) -> tuple | None:
    if (not available(account) or
            (account.get("kind") == "subscription_login" and account.get("login_state") != "logged_in")):
        return None
    load = account_load(account)
    quota = _quota_rank(account)
    return (*quota, load) if load < 1 and quota is not None else None


def recommend_backend_routes(backends: list[dict], accounts: list[dict]) -> None:
    """Annotate each offered backend without removing manually selectable routes."""
    ranks = {account["account_id"]: rank for account in accounts
             if (rank := _available_rank(account)) is not None}
    for backend in backends:
        choices = [route for route in backend["routes"] if route["account_id"] in ranks]
        selected = min(choices, key=lambda r: (ranks[r["account_id"]], r["account_id"]), default=None)
        backend["recommended_route"] = selected["backend_route_id"] if selected else None


def same_model_candidates(accounts: list[dict], source: Mapping[str, Any], *, model: str,
                          effort: str = "", excluded=()) -> list[dict]:
    """Choose a compatible peer with spare capacity."""
    ranked = []
    for account in accounts:
        catalog = account.get("selection_catalog") or {}
        if (not compatible(account, source) or account["account_id"] in excluded
                or catalog.get("fresh") is not True
                or not model or model not in catalog.get("models", [])):
            continue
        rank = _available_rank(account)
        if rank is None:
            continue
        other_effort = bool(effort and effort not in (catalog.get("efforts_by_model") or {}).get(model, []))
        ranked.append(((rank, other_effort, account["account_id"]), account))
    return [account for _, account in sorted(ranked, key=lambda item: item[0])]


def observations() -> list[dict]:
    from ..service_client import get_execution_service
    return list(get_execution_service().accounts().get("accounts") or [])


def registered_candidates(provider: str, *, anchor: str = "", model: str = "", effort: str = "",
                          accounts=None, registered_accounts=None) -> list[tuple[dict, dict]]:
    """Anchor billing to a registered account ID, never another account's route alias."""
    from .registrations import registrations
    from .types import DefaultAccountUnavailable
    rows = registrations(provider) if registered_accounts is None else [
        row for row in registered_accounts if row.get("provider") == provider]
    source = next((row for row in rows if row["account_id"] == anchor), None) if anchor else None
    if anchor and source is None:
        raise DefaultAccountUnavailable("The configured account scope no longer exists; waiting for configuration")
    if source is None:
        # An unqualified request may use subscriptions; it never opts into API billing.
        source = {"provider": provider, "kind": "subscription_login"}
    registered = {row["account_id"]: row for row in rows if row.get("enabled") is not False}
    # Registration and monitor snapshots are read independently. An ID can
    # survive a route or billing change, or be reused after deletion.
    samples = [sample for sample in (observations() if accounts is None else accounts)
               if (row := registered.get(sample.get("account_id"))) is not None
               and sample.get("backend_route_id", sample.get("route_id", "")) == row.get("route_id", "")
               and compatible(sample, row)]
    return [(sample, registered[sample["account_id"]])
            for sample in candidates(samples, source, model=model, effort=effort)]


def select(provider: str, *, anchor: str = "", model: str = "", effort: str = "", accounts=None, registered_accounts=None) -> dict:
    from .types import DefaultAccountUnavailable

    selected = registered_candidates(provider, anchor=anchor, model=model, effort=effort,
                                     accounts=accounts, registered_accounts=registered_accounts)
    if not selected:
        raise DefaultAccountUnavailable("No compatible account is available")
    return selected[0][1]
