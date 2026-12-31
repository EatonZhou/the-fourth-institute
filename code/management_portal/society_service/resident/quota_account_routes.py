from __future__ import annotations
from typing import Any, Callable, Iterable, Mapping
from ..domain_ports import execution_port
from . import backend as resident_backend
from . import default_backend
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
    """Resolve intake against the same account snapshot used to assess quota."""

    accounts = list(accounts)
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
        # A rejected turn belongs to its real route until the switch commits.
        # A preview of a different account cannot release the rejection.
        rejected = str(record.get("intake_transition_id") or "").startswith("quota:rejected:")
        if not rejected and not has_session_binding(binding) and route_id and default_backend.selection_mode(record) == "auto":
            # The saved route anchors billing. The new session may use another
            # permitted account with a compatible model and effort.
            try:
                selected = default_backend.configuration(record, binding, accounts=accounts, observe_only=True)
            except default_backend.DefaultAccountUnavailable:
                # Keep the existing quota guard while there is no selectable account.
                return account_routes.get((provider, route_id), "")
            route_id = selected["backend_route_id"]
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
