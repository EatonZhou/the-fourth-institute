"""Account facts and eligibility for Resident migrations.

Both failure recovery and Family supervision use the authenticated account list.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

from management_portal.execution.providers.catalog import AGENT_PROVIDERS

from management_portal.execution.accounts.selection import available
from . import backend as resident_backend
from .quota_account_routes import _resident_quota_account_resolver

def _percent(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 100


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
                     priority=None, account_order=(), threshold=15, model="", effort="", tier="",
                     include_discovered=False, principal="", catalog_reader=None) -> dict:
    from management_portal.execution.accounts.migration_types import default_model_order, migration_type
    from management_portal.execution.accounts.selection import candidates, same_model_candidates, account_load, catalog_fresh

    source = next((a for a in accounts if a.get("provider") == provider
                   and str(a.get("backend_route_id") or "") == route), None)
    if not source:
        return {}
    positions = {key: index for index, key in enumerate(account_order)}
    eligible = []
    excluded = {*tried, source["account_id"]}
    for account in accounts:
        if account["account_id"] in excluded:
            continue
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

    # A depleted account cannot be a migration target. Resolve permissions
    # once for the viable targets, before model discovery or ranking.
    if principal and eligible:
        from management_portal.execution.accounts.backends import usable
        eligible = usable(principal, eligible)

    def first(group, anchor, selected_model):
        # Mapping effort across different models requires the explicit migration list below.
        same = selected_model == _migration_model(source, model) and anchor["provider"] == provider
        required = {"effort": effort, "tier": tier} if same else {}
        if catalog_reader and selected_model and anchor.get("kind") == "subscription_login":
            # A newly started monitor can have quota but no catalogs during the
            # query cooldown. Check only authorized, compatible peers, in order.
            ordered_peers = candidates(group, anchor, model=selected_model)
            for peer in sorted(ordered_peers, key=lambda a: positions.get(a["account_id"], len(positions))):
                if account_load(peer) >= 1 or peer.get("login_state") != "logged_in":
                    continue
                observed = peer.get("selection_catalog") or {}
                if not catalog_fresh(observed) or (same and tier and "service_tiers_by_model" not in observed):
                    peer = {**peer, "selection_catalog": catalog_reader(peer)}
                if same_model_candidates([peer], anchor, model=selected_model, **required):
                    return peer
            return {}
        peers = same_model_candidates(group, anchor, model=selected_model, **required)
        # Preserve quota ordering among peers without an explicit preference.
        return min(peers, key=lambda a: positions.get(a["account_id"], len(positions)), default={})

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
            if catalog.get("fresh") is not True:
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
    """Family supervision and migration inspect the same ownership as quota intake."""
    binding = resident_backend.session_record(record)
    account_id = _resident_quota_account_resolver(accounts)(record, binding)
    return next((account for account in accounts if account["account_id"] == account_id), {})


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
    if provider == source_provider and selected["model"] == settings.get("model"):
        from management_portal.execution.resident.configuration import require_selected_options
        require_selected_options(settings, {**settings, **selected})
    return {"target_provider": provider, "target_account": route,
            "context_strategy": "preserve", **selected}
