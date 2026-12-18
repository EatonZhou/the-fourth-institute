from __future__ import annotations
from typing import Any, Callable, Iterable, Mapping
from management_portal.execution.accounts.quota import MAX_SAMPLE_AGE_SECONDS, finite_number
from ..domain_ports import execution_port
from . import backend as resident_backend
from .default_backend import awaits_account_choice, has_session_binding


def _execution_account_routes(
    accounts: Iterable[Mapping[str, Any]],
) -> tuple[dict[tuple[str, str], str], set[str]]:
    routes: dict[tuple[str, str], str] = {}
    account_ids = set()
    for account in accounts:
        account_id = str(account.get("account_id") or "").strip()
        provider = str(account.get("provider") or "").strip()
        route_id = str(account.get("backend_route_id") or "").strip()
        if not account_id or not provider:
            raise ValueError("Execution account catalog entry is incomplete")
        key = (provider, route_id)
        previous = routes.get(key)
        if previous and previous != account_id:
            raise ValueError("Execution account routes must be unique per provider")
        routes[key] = account_id
        account_ids.add(account_id)
    return routes, account_ids


def _resident_quota_account_resolver(
    accounts: Iterable[Mapping[str, Any]],
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], str]:
    """Resolve account ownership once per distinct unbound Resident route."""

    account_routes, account_ids = _execution_account_routes(accounts)
    resolved_defaults: dict[tuple[str, str], str] = {}

    def resolve(
        record: Mapping[str, Any],
        binding: Mapping[str, Any],
    ) -> str:
        provider, route_id = resident_backend.execution_account_key(record, binding)
        # A fresh release deliberately has no source Model API route. Such a
        # Resident is unassigned, not an error in every account's read-only view.
        if not provider:
            return ""
        # A direct API can name a shared execution account. This alias is
        # never a native Provider's empty route.
        if resident_backend.execution_backend(record) == "provider_api":
            return account_routes.get((provider, ""), provider if provider in account_ids else "")
        # A live Session owns the entire route, including an empty service
        # route. A missing catalog row cannot authorize a fresh selection.
        if has_session_binding(binding) or route_id or (provider, route_id) in account_routes:
            return account_routes.get((provider, route_id), "")
        # Asking Execution to select a default would charge the Resident to
        # an unrelated account and can close intake or initiate a migration.
        if awaits_account_choice(record):
            return ""

        configuration = record.get("backend_binding") or {}
        provider_profile = str(
            record.get("provider_profile")
            or configuration.get("provider_profile")
            or ""
        ).strip()
        selector = (provider, provider_profile)
        if selector not in resolved_defaults:
            account = execution_port.service().resolve_account(
                provider,
                runtime_options={
                    "provider_profile": provider_profile,
                },
                allow_unassigned=True,
            )
            account_id = str(account.get("account_id") or "").strip()
            resolved_route = str(account.get("backend_route_id") or "").strip()
            if (
                account_id
                and account_routes.get((provider, resolved_route)) != account_id
            ):
                raise ValueError(
                    "Resolved Execution account is absent from the account catalog"
                )
            resolved_defaults[selector] = account_id
        return resolved_defaults[selector]

    return resolve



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


def _observed_intake(account, now):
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
