"""Account facts and eligibility for Resident migrations.

Weekly headroom is distinct from the scheduler's minimum across all windows.
Both failure recovery and Family supervision use the authenticated account list.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

from management_portal.execution.providers.catalog import AGENT_PROVIDERS

from management_portal.execution.accounts.selection import available

def _percent(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100


def weekly_remaining(account: Mapping[str, Any]) -> float | None:
    quota = account.get("quota_reserve") or {}
    if quota.get("fresh") is not True:
        return None
    weekly = [w for w in quota.get("windows") or []
              if w.get("window") in {"seven_day", "weekly", "week"}
              or w.get("window_duration_mins") == 10080]
    if not weekly or any(not _percent(w.get("remaining_percent")) for w in weekly):
        return None
    return min(float(w["remaining_percent"]) for w in weekly)


def reserve_remaining(account: Mapping[str, Any]) -> float | None:
    """Fresh limiting-window percentage; unknown observations remain unknown."""
    quota = account.get("quota_reserve") or {}
    if quota.get("fresh") is not True:
        return None
    if quota.get("used_up") is True:
        return 0.0
    remaining = quota.get("remaining")
    if type(remaining) in (int, float) and math.isfinite(remaining) and remaining <= 0:
        return 0.0
    windows = quota.get("windows") or []
    if not windows or any(not _percent(w.get("remaining_percent")) for w in windows):
        return None
    return min(float(w["remaining_percent"]) for w in windows)


def account_available(account: Mapping[str, Any]) -> bool:
    return account.get("provider") in AGENT_PROVIDERS and available(account)


def _migration_model(source, configured):
    catalog = source.get("selection_catalog") or {}
    return configured or (catalog.get("default_model", "") if catalog.get("fresh") is True else "")


def fallback_account(accounts: list[dict], provider: str, route: str, tried: list[str], *,
                     priority=None, account_order=(), threshold=15, model="", effort="",
                     include_discovered=False, principal="") -> dict:
    from management_portal.execution.accounts.migration_types import default_model_order, migration_type
    from management_portal.execution.accounts.selection import same_model_candidates

    source = next((a for a in accounts if a.get("provider") == provider
                   and str(a.get("backend_route_id") or "") == route), None)
    if not source:
        return {}
    positions = {key: index for index, key in enumerate(account_order)}
    eligible = []
    if principal:
        from management_portal.execution.accounts.backends import usable
        # A switch target must be an account whose AI backend the Resident may use; the source stays as it is.
        accounts = usable(principal, accounts)
    for account in accounts:
        quota = account.get("quota_reserve") or {}
        if (not account_available(account) or quota.get("status") != "available"
                or quota.get("complete") is False or quota.get("fresh") is not True
                or (quota.get("close_threshold") or {}).get("metric", "percent") != "percent"):
            continue
        remaining = quota.get("remaining")
        if quota.get("windows"):
            observed = reserve_remaining(account)
            if observed is None:
                continue
            remaining = min(remaining, observed) if _percent(remaining) else observed
        if _percent(remaining) and remaining > threshold and not quota.get("used_up"):
            eligible.append(account)

    def first(group, anchor, selected_model):
        peers = same_model_candidates(group, anchor, model=selected_model, effort=effort,
                                      excluded=[*tried, source["account_id"]])
        return min(peers, key=lambda a: (positions.get(a["account_id"], len(positions)), a["account_id"]),
                   default={})

    own = first(eligible, source, _migration_model(source, model))
    if own:
        return own
    ordered = list(priority or ())
    if include_discovered:
        current_kind = migration_type(source)["id"]
        current_pair = (current_kind, _migration_model(source, model))
        known = {(row["kind"], row["model"]) for row in ordered}
        discovered = set()
        for account in eligible:
            catalog = account.get("selection_catalog") or {}
            if account["account_id"] == source["account_id"] or catalog.get("fresh") is not True:
                continue
            kind = migration_type(account)["id"]
            # Newly observed paid scopes require explicit billing consent.
            if kind != current_kind and account.get("kind") != "subscription_login":
                continue
            discovered.update((kind, name) for name in catalog.get("models") or [] if name)
        ordered.extend(default_model_order(discovered - known - {current_pair}, provider))
    for row in ordered:
        if not row["model"] or row.get("enabled") is False:
            continue
        group = [a for a in eligible if migration_type(a)["id"] == row["kind"]]
        if group and (target := first(group, group[0], row["model"])):
            return {**target, "migration_model": row["model"]}
    return {}


def resident_account(record: Mapping[str, Any], accounts: list[dict[str, Any]]) -> dict[str, Any]:
    from . import backend as resident_backend

    provider = resident_backend.execution_provider(record)
    binding = resident_backend.session_record(record)
    # For provider_api the Resident route identifies the API provider, while
    # the Execution account has an empty native route. Keep session pinning
    # and this provider/account distinction in the shared backend owner.
    route = resident_backend.execution_account_route(record, binding)
    if not route:
        try:
            configured = resident_backend.execution_account(record, binding)
        except (ValueError, KeyError):
            # Fresh installations may accept work before a default AI exists.
            # This is an absent account observation, not a recovery failure.
            return {}
        provider = str(configured.get("provider") or provider)
        route = str(configured.get("backend_route_id") or "")
    return next((a for a in accounts if a.get("provider") == provider
                 and str(a.get("backend_route_id") or "") == route), {})


def migration_target_options(account: Mapping[str, Any], source_provider: str,
                             *, source_settings: Mapping[str, Any] | None, source_account=None) -> dict[str, Any]:
    """Freeze model/effort in every automatic restart, including same-kind moves."""
    from management_portal.execution.accounts.migration_settings import migration_settings

    provider = str(account["provider"])
    route = str(account.get("backend_route_id") or "")
    catalog = account.get("selection_catalog") or {}
    if catalog.get("fresh") is not True:
        catalog = AGENT_PROVIDERS[provider].catalog(route)
    settings = source_settings or {}
    selected = migration_settings(catalog, source_provider=source_provider,
                                  target_provider=provider, target_model=account.get("migration_model", ""),
                                  model=_migration_model(source_account or {}, settings.get("model")),
                                  effort=str(settings.get("reasoning_effort") or ""))
    return {"target_provider": provider, "target_account": route,
            "context_strategy": "preserve", **selected}
