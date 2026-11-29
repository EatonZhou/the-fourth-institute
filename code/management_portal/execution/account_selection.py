"""One account-selection policy for new sessions and quota recovery.

Registration supplies identity; AccountMonitor supplies observations. Selection
never refreshes credentials, spends credits, or changes a session binding.
"""
from __future__ import annotations

from typing import Any, Mapping


from .account_selection_contract import mode  # public policy surface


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
        eligible.append(account)
    def rank(account):
        return (account.get("account_id") != current, account_load(account), account["account_id"])
    return sorted(eligible, key=rank)


def account_load(account):
    occupied = account.get("active_count", 0) + account.get("queued_count", 0)
    return occupied / max(1, account.get("max_concurrency") or 1)


def _available_load(account: Mapping[str, Any]) -> float | None:
    if (not available(account) or
            (account.get("kind") == "subscription_login" and account.get("login_state") != "logged_in")):
        return None
    load = account_load(account)
    return load if load < 1 else None


def recommend_backend_routes(backends: list[dict], accounts: list[dict]) -> None:
    """Annotate each offered backend without removing manually selectable routes."""
    ranks = {account["account_id"]: rank for account in accounts
             if (rank := _available_load(account)) is not None}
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
        rank = _available_load(account)
        if rank is None:
            continue
        other_effort = bool(effort and effort not in (catalog.get("efforts_by_model") or {}).get(model, []))
        ranked.append(((rank, other_effort, account["account_id"]), account))
    return [account for _, account in sorted(ranked, key=lambda item: item[0])]


def observations() -> list[dict]:
    from .service import get_execution_service
    return list(get_execution_service().accounts().get("accounts") or [])


def select(provider: str, *, anchor: str = "", model: str = "", effort: str = "", accounts=None, registered_accounts=None) -> dict:
    from .account_registrations import registrations
    from .accounts import DefaultAccountUnavailable
    rows = registrations(provider) if registered_accounts is None else [
        row for row in registered_accounts if row.get("provider") == provider]
    source = next((row for row in rows if row["account_id"] == anchor or row["route_id"] == anchor), None) if anchor else None
    if anchor and source is None:
        raise DefaultAccountUnavailable("The configured account scope no longer exists; waiting for configuration")
    if source is None:
        # An unqualified request may use subscriptions; it never opts into API billing.
        source = {"provider": provider, "kind": "subscription_login"}
    registered = {row["account_id"]: row for row in rows if row.get("enabled") is not False}
    samples = [sample for sample in (observations() if accounts is None else accounts)
               if sample.get("account_id") in registered]
    selected = candidates(samples, source, model=model, effort=effort)
    if not selected:
        raise DefaultAccountUnavailable("No compatible account is available")
    return next(row for row in rows if row["account_id"] == selected[0]["account_id"])


def priority_candidates(accounts: list[dict], priority: list[str], *, source=None, model="", effort="", excluded=()) -> list[dict]:
    """Order explicitly allowed kinds; each target must advertise a usable model."""
    from .account_migration_types import migration_type
    from .provider_catalog import AGENT_PROVIDERS
    ordered = []
    for kind in priority:
        group = []
        for account in accounts:
            if account.get("provider") not in AGENT_PROVIDERS or migration_type(account)["id"] != kind:
                continue
            same = source is not None and compatible(account, source)
            catalog = account.get("selection_catalog") or {}
            from .account_migration_settings import migration_settings
            if catalog.get("fresh") is True:
                try:
                    selected = migration_settings(catalog, source_provider=(source or {}).get("provider", ""),
                                                  target_provider=account["provider"], model=model, effort=effort)
                except ValueError:
                    continue
                target_model, target_effort = selected["model"], selected["reasoning_effort"]
            else:
                target_model, target_effort = (model, effort) if same else ("", "")
            if candidates([account], account, model=target_model, effort=target_effort,
                          excluded=excluded):
                group.append(account)
        if group:
            ordered.extend(candidates(group, group[0], excluded=excluded))
    return ordered
