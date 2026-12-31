"""Backend-neutral account identity, observations and scheduling contract.

Adapters own native route aliases, transports and quota parsing. Account IDs are
opaque outside those adapters. Existing capacity keys remain adapter metadata,
so renaming a public account never resets saved limits or dispatch timestamps.
"""
from __future__ import annotations

from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
from management_common.postgres.database import has_enlisted_connection
from management_common.state.notifications import GenerationCache
from management_common.account_concurrency import DEFAULT_ACCOUNT_CONCURRENCY

import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Protocol

from .types import AccountAdapter, AccountLoginRequired as AccountLoginRequired, DefaultAccountUnavailable, ExecutionAccount

_BATCH = threading.local()
_DEFAULT_CATALOGS = GenerationCache(max_entries=16)
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageIdentities:
    """One snapshot of Backend identities for catalog, ledger writes and reads."""

    backends: set[str]
    profiles: dict[str, tuple[str, str]]
    accounts: dict[tuple[str, str], tuple[str, str]]

    def normalize(self, provider: str, account_id: str = "") -> tuple[str, str]:
        exact = self.accounts.get((provider, account_id))
        if exact is not None:
            return exact
        return provider, account_id

    def source_providers(self, backend: str) -> list[str]:
        """Candidate SQL keys; exact account normalization follows the query."""
        return sorted({backend}
                      | {key[0] for key, value in self.accounts.items() if value[0] == backend})


def _catalog_transaction():
    from management_common.portal.database import _database_schema
    if not has_enlisted_connection(_database_schema("execution_accounts"), _database_schema("model_apis")):
        return False
    from . import registration_store
    from ..providers import model_api_store
    return any(registration_store.needs_transaction_snapshot(store.database())
               for store in (registration_store, model_api_store))


class ExecutionAccounts:
    def __init__(self, adapters: tuple[AccountAdapter, ...], *, provider_registry=None, dynamic=False) -> None:
        from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry

        self.provider_registry = provider_registry or shared_ai_provider_registry
        self.dynamic = dynamic
        adapter_map = {adapter.provider: adapter for adapter in adapters}
        entries = tuple(account for adapter in adapters for account in adapter.accounts())
        accounts = {account.account_id: account for account in entries}
        self._catalog = None, (adapter_map, accounts)
        if len(accounts) != len(entries):
            raise ValueError("Execution account IDs must be globally unique")

    @staticmethod
    def _catalog_snapshot(clock):
        from management_common.portal.database import _database_schema
        return clock.snapshot(*(_database_schema(schema) + ":account_catalog:*"
                                for schema in ("execution_accounts", "model_apis")))

    def _catalog_maps(self):
        if not self.dynamic:
            return self._catalog[1]
        def load():
            current = default_execution_accounts(provider_registry=self.provider_registry, tolerate_unavailable=True)
            return current.adapters, current._accounts
        if _catalog_transaction():
            return load()
        from management_common.state.notifications import generations
        clock = generations()
        token, maps = self._catalog
        if clock.current(token):
            return maps
        token = self._catalog_snapshot(clock)
        maps = load()
        if clock.current(token):
            self._catalog = token, maps
        return maps

    def refresh(self):
        self._catalog_maps()

    @property
    def adapters(self):
        return self._catalog_maps()[0]

    @property
    def _accounts(self):
        return self._catalog_maps()[1]

    def accounts(self) -> tuple[ExecutionAccount, ...]:
        return tuple(self._accounts.values())

    def get(self, account_id: str) -> ExecutionAccount:
        return self._lookup(self._accounts, account_id)

    @staticmethod
    def _lookup(accounts, account_id: str) -> ExecutionAccount:
        # Provider-local aliases may also be real IDs in the global account catalog.
        if account_id in accounts:
            return accounts[account_id]
        for account in accounts.values():
            if account_id in account.aliases:
                return account
        raise ValueError(f"unknown Execution account: {account_id}")

    def resolve(self, provider: str, route_id: str = "", options: dict[str, Any] | None = None, *, bound: bool = False) -> ExecutionAccount | None:
        return self._resolve(*self._catalog_maps(), provider, route_id, options, bound=bound)

    @staticmethod
    def _resolve(adapters, registered, provider, route_id="", options=None, *, bound=False) -> ExecutionAccount | None:
        adapter = adapters.get(provider)
        options = options or {}
        if adapter and not bound and not route_id and not options.get("provider_profile"):
            from ..providers.catalog import AGENT_PROVIDERS
            if provider in AGENT_PROVIDERS:
                from .selection import select
                route_id = select(provider, model=options.get("model", ""),
                                  effort=options.get("reasoning_effort", ""), tier=options.get("service_tier", ""))["route_id"]
        return adapter.resolve(route_id, options, bound=bound) if adapter else registered.get(provider)

    def canonical_route(self, provider: str, route_id: object) -> str:
        adapter = self.adapters.get(provider)
        if not adapter or not str(route_id or "").strip():
            return ""
        normalize = getattr(adapter, "canonical_route", None)
        if callable(normalize):
            return str(normalize(route_id) or "")
        try:
            return str(adapter.resolve(str(route_id), {}, bound=True).route_id)
        except ValueError:
            return ""

    def resident_selection(self, provider: str, source_route: str = "") -> dict[str, Any]:
        adapter = self.adapters.get(provider)
        select = getattr(adapter, "resident_selection", None)
        if callable(select):
            return select(source_route)
        return {"enabled": False, "account_ids": [], "source_account_id": "", "default_account_id": ""}

    def derive_resident_account(self, definition, source_route: str, source_has_session: bool,
                                requested: str, inherited_settings: dict[str, Any]) -> dict[str, Any]:
        adapter = self.adapters[definition.provider]
        derive = getattr(adapter, "derive_resident_account", None)
        if callable(derive):
            return derive(source_route, source_has_session, requested, inherited_settings)
        account = adapter.resolve(requested or source_route, {}, bound=False)
        if account is None:
            raise ValueError(f"{definition.label} Fork requires an execution account")
        from ..resident.configuration import require_selected_options
        route = account.route_id
        resolved = definition.runtime_adapter().reconcile(definition, route, inherited_settings)
        require_selected_options(inherited_settings, resolved)
        return {
            "backend_route_id": route,
            "provider_profile": route,
            "runtime_settings": resolved,
        }

    def configuration(self, provider: str, route_id: str = "", options: dict[str, Any] | None = None,
                      *, allow_unassigned: bool = False, bound: bool = False) -> dict[str, Any]:
        """Public identity; read-only ownership may have no configured default."""
        try:
            account = self.resolve(provider, route_id, options, bound=bound)
        except DefaultAccountUnavailable:
            if not allow_unassigned or route_id:
                raise
            return {}
        if account is not None:
            from .registrations import registration
            row = registration(account.account_id)
            return {"account_id": account.account_id, "provider": account.provider,
                    "backend_route_id": account.route_id, "capacity_key": account.capacity_key,
                    "quota_protection_enabled": account.quota_enabled,
                    "enabled": row["enabled"] if row else True,
                    "account_status": "disabled" if row and not row["enabled"] else "enabled"}
        return {}

    def for_request(self, request: dict[str, Any]) -> ExecutionAccount | None:
        if request.get("service_type") == "chat_completion":
            return self._accounts.get(str(request.get("provider") or ""))
        if request.get("service_type") != "agent_session":
            return None
        # Admission and usage consume prepared requests. A stored native route
        # is already selected, including a service account with an empty route.
        session = request.get("session") or {}
        return self.resolve(str(request.get("provider") or ""),
                            str(session.get("backend_route_id") or ""),
                            request.get("runtime_options") or {},
                            bound="backend_route_id" in session)

    @staticmethod
    def usage_backends() -> set[str]:
        from ..providers.catalog import AGENT_PROVIDERS
        return set(AGENT_PROVIDERS)

    def usage_identities(self, entries=None) -> UsageIdentities:
        from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
        backends = self.usage_backends()
        profiles, accounts = {}, {}
        for entry in shared_ai_provider_registry.entries() if entries is None else entries:
            provider, account_id = entry["provider"], entry["id"]
            identity = (provider, account_id)
            profiles[account_id] = identity
            accounts[(entry["provider"], account_id)] = identity
        for account in self.accounts():
            # Adapters own historical ledger aliases independently of
            # today's HTTP API catalog. Real API identities take priority.
            for source in account.usage_aliases:
                accounts.setdefault(source, (account.provider, account.account_id))
        return UsageIdentities(backends, profiles, accounts)

    def usage_catalog(self) -> list[dict[str, str]]:
        from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
        entries = shared_ai_provider_registry.entries()
        identities = self.usage_identities(entries)
        catalog = {identities.profiles.get(a.provider, identities.normalize(a.provider, a.account_id))
                   for a in self.accounts()}
        catalog.update(identities.profiles[entry["id"]] for entry in entries if AIProviderRegistry.is_enabled(entry))
        return [{"provider": provider, "account_id": account_id} for provider, account_id in sorted(catalog)]

    def usage_identity(self, request: dict[str, Any]) -> tuple[str, str]:
        """Resolve the actual execution route, never a Resident's current binding."""
        provider = str(request.get("provider") or "unknown").strip().lower()
        if request.get("service_type") == "chat_completion":
            from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
            try:
                entry = shared_ai_provider_registry.get(provider)
            except (KeyError, ValueError):
                return provider, provider
            return self.usage_identities([entry]).normalize(str(entry.get("provider") or provider), str(entry.get("id") or provider))
        try:
            account = self.for_request(request)
        except (KeyError, ValueError):
            account = None
        provider, account_id = (account.provider, account.account_id) if account else (provider, "")
        return provider, account_id

    def reroute(self, request: dict[str, Any], route_id: str) -> dict[str, Any]:
        """Apply a selected route and its adapter-owned runtime settings together."""
        provider = str(request.get("provider") or "")
        account = self.resolve(provider, route_id)
        if account is None:
            raise ValueError("unknown account route")
        return {**request, "session": {**(request.get("session") or {}), "backend_route_id": account.route_id},
                "runtime_options": self.route_options(account, request.get("runtime_options") or {})}

    def route_options(self, account: ExecutionAccount, options: dict[str, Any]) -> dict[str, Any]:
        update = getattr(self.adapters.get(account.provider), "route_options", None)
        return update(account, options) if update is not None else options

    def observes_passively(self, account: ExecutionAccount) -> bool:
        check = getattr(self.adapters.get(account.provider), "observes_passively", None)
        return callable(check) and check(account) is True

    def observe(self, account: ExecutionAccount, *, force: bool = False, passive: bool = False) -> dict[str, Any]:
        if passive:
            return self.adapters[account.provider].observe(account, passive=True)
        return self.adapters[account.provider].observe(account, force=force)

    def runtime_catalog(self, account_id: str = "", *, backend: str = "", include_backends: bool = False) -> dict[str, Any]:
        from ..providers.catalog import AGENT_PROVIDERS
        if include_backends:
            from .registrations import registrations
            disabled = {row["account_id"] for row in registrations() if not row["enabled"]}
            # A transaction can rebuild the entire account registry on each
            # lookup. Resolve its maps once, keeping the registered route order.
            adapters, registered = self._catalog_maps()
            by_provider: dict[str, list[ExecutionAccount]] = {}
            for account in registered.values():
                if account.account_id not in disabled:
                    by_provider.setdefault(account.provider, []).append(account)
            rows = []
            for definition in AGENT_PROVIDERS.values():
                accounts = by_provider.get(definition.provider, [])
                adapter = adapters.get(definition.provider)
                select = getattr(adapter, "resident_selection", None)
                row = {"backend": definition.provider, "provider": definition.provider, "label": definition.label,
                       "seeded_compaction": definition.seeded_compaction,
                       "runtime_settings": list(definition.runtime_settings), "operations": sorted(definition.operations),
                       "runtime_capabilities": definition.runtime_capabilities(),
                       "account_selection": {"enabled": callable(select)},
                       "routes": []}
                for account in accounts:
                    route = {"account_id": account.account_id, "backend_route_id": account.route_id, "label": account.account_id}
                    # Configured model capabilities are local adapter data. Live
                    # catalogs are read only when that account is selected.
                    if definition.local_catalog:
                        try:
                            route.update(self._agent_runtime_catalog(definition, adapter, account))
                        except AccountLoginRequired as error:
                            LOGGER.warning("Runtime catalog requires login for %s: %s", account.account_id, error)
                            continue
                        except Exception:  # noqa: BLE001 - one broken route must not hide the others
                            LOGGER.warning("Runtime catalog unavailable for %s", account.account_id, exc_info=True)
                            continue
                    row["routes"].append(route)
                selection = select("") if callable(select) else {}
                default = selection.get("default_account_id") or getattr(definition, "unqualified_route", lambda: definition.default_route)()
                row["default_route"] = next((a.route_id for a in accounts if default in (a.account_id, a.route_id)),
                                             accounts[0].route_id if accounts else "")
                rows.append(row)
            api_entries = [entry for entry in self.provider_registry.entries()
                           if AIProviderRegistry.supports_model_api(entry)
                           and entry["id"] in registered and entry["id"] not in disabled]
            if api_entries:
                from ..resident.configuration import api_capabilities
                capabilities = api_capabilities()
                rows.append({"backend": "provider_api", "provider": "provider_api", "label": "Model API",
                             "runtime_settings": capabilities["settings"], "operations": [],
                             "runtime_capabilities": capabilities, "account_selection": {"enabled": False},
                             "routes": [{**self._api_route(entry, registered[entry["id"]]), "label": entry["id"]}
                                        for entry in api_entries]})
            return {"schema": "tfi.agent-backends", "backends": rows}
        adapters, registered = self._catalog_maps()
        if backend == "provider_api":
            return self._api_runtime_catalog(self.provider_registry.get(account_id), registered)
        definition = AGENT_PROVIDERS.get(backend)
        account = (self._lookup(registered, account_id) if account_id else
                   self._resolve(adapters, registered, definition.provider if definition else "codex"))
        if account is None:
            raise ValueError("Backend has no runtime account")
        if account.provider not in AGENT_PROVIDERS:
            return self._api_runtime_catalog(self.provider_registry.get(account.account_id), registered)
        return self._agent_runtime_catalog(AGENT_PROVIDERS[account.provider], adapters[account.provider], account)

    @staticmethod
    def _agent_runtime_catalog(definition, adapter, account: ExecutionAccount) -> dict[str, Any]:
        result = adapter.catalog(account)
        capabilities = definition.runtime_capabilities()
        return {**result, "schema": "tfi.agent-runtime-catalog", "backend": definition.provider,
                "provider": definition.provider, "account_id": account.account_id, "backend_route_id": account.route_id,
                "account_kind": account.kind,
                "runtime_settings": capabilities["settings"], "operations": capabilities["operations"],
                "runtime_capabilities": capabilities, "account_selection": {"enabled": True, "modes": ["auto", "fixed"]}}

    def _api_runtime_catalog(self, entry, registered) -> dict[str, Any]:
        if not AIProviderRegistry.supports_model_api(entry):
            raise ValueError("backend_route_id must reference an enabled Model API")
        selected = self._api_route(entry, self._lookup(registered, entry["id"]))
        selected["api_routes"] = [
            self._api_route(item, registered[item["id"]])
            for item in self.provider_registry.entries()
            if AIProviderRegistry.supports_model_api(item) and item["id"] in registered
        ]
        return selected

    @staticmethod
    def _api_route(entry: dict[str, Any], account: ExecutionAccount) -> dict[str, Any]:
        from .adapters import ApiProfileAccounts
        from ..resident.configuration import api_capabilities
        from ..providers.model_api.api_protocols import protocol_settings

        # A native agent and direct API calls can use the same billing account.
        # The selected backend owns model capabilities; the account keeps its
        # single scheduler identity and capacity settings.
        result = ApiProfileAccounts(entry).catalog(account)
        capabilities = api_capabilities()
        return {**result, "schema": "tfi.agent-runtime-catalog", "backend": "provider_api",
                "provider": "provider_api", "account_id": account.account_id, "backend_route_id": entry["id"],
                "api_protocol": entry["kind"], "api_settings": protocol_settings(entry),
                "runtime_settings": capabilities["settings"], "operations": [], "runtime_capabilities": capabilities}


def default_execution_accounts(*, account_registry=None, provider_registry=None, tolerate_unavailable=False) -> ExecutionAccounts:
    from management_common.portal.database import _database_schema, portal_database_url
    from management_common.state.notifications import generations
    if account_registry is not None or provider_registry is not None or _catalog_transaction():
        return _build_accounts(account_registry, provider_registry, tolerate_unavailable, dynamic=False)
    dsn = portal_database_url()
    keys = tuple(_database_schema(schema) + ":account_catalog:*" for schema in ("execution_accounts", "model_apis"))
    return _DEFAULT_CATALOGS.read((dsn, tolerate_unavailable), keys,
                                  lambda: _build_accounts(None, None, tolerate_unavailable, dynamic=True),
                                  clock=generations())


def _build_accounts(account_registry, provider_registry, tolerate_unavailable, *, dynamic):
    from . import adapters as account_adapters
    from ..providers.catalog import AGENT_PROVIDERS
    from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry
    from management_common.state.notifications import generations
    token = ExecutionAccounts._catalog_snapshot(generations()) if dynamic else None
    adapters = tuple(
        getattr(account_adapters, provider.account_adapter)(account_registry=account_registry, provider_registry=provider_registry)
        if provider.account_adapter else account_adapters.ConfiguredAccounts(provider, tolerate_unavailable=tolerate_unavailable)
        for provider in AGENT_PROVIDERS.values()
    )
    existing = {account.account_id for adapter in adapters for account in adapter.accounts()}
    from .registrations import registrations
    rows = registrations("provider_api")
    registry = provider_registry or shared_ai_provider_registry
    entries = {entry["id"]: entry for entry in registry.entries()}
    profiles = tuple(account_adapters.ApiProfileAccounts(entries.get(row["config"]["api_id"], {"id": row["config"]["api_id"]}), row)
                     for row in rows if row["account_id"] not in existing)
    catalog = ExecutionAccounts((*adapters, *profiles), provider_registry=provider_registry, dynamic=dynamic)
    catalog._catalog = token, catalog._catalog[1]
    return catalog


@contextmanager
def shared_account_configuration() -> Iterator[None]:
    """Build the account adapters once for a batch read of many Residents.

    Building them reads every Provider's account files and the Model API
    registry; a list of fifty Residents rebuilt them fifty times. Configuration
    read inside one batch comes from one build, so nothing that changes it may
    run inside the scope.
    """
    if getattr(_BATCH, "active", False):
        yield
        return
    _BATCH.active, _BATCH.accounts = True, None
    try:
        yield
    finally:
        _BATCH.active, _BATCH.accounts = False, None


def resolve_account_configuration(provider: str, backend_route_id: str = "", *, runtime_options=None,
                                  bound: bool = False) -> dict[str, Any]:
    """Use the execution resolver's binding semantics even for identity-only reads."""
    if getattr(_BATCH, "active", False):
        if _BATCH.accounts is None:
            _BATCH.accounts = default_execution_accounts(tolerate_unavailable=True)
        accounts = _BATCH.accounts
    else:
        accounts = default_execution_accounts(tolerate_unavailable=True)
    return accounts.configuration(provider, backend_route_id, runtime_options, bound=bound)


def runtime_configuration_catalog() -> dict[str, Any]:
    from ..service_client import get_execution_service
    from ..transport import ExecutionServiceUnavailable
    try:
        return get_execution_service().runtime_catalog(include_backends=True)
    except ExecutionServiceUnavailable:
        return default_execution_accounts(tolerate_unavailable=True).runtime_catalog(include_backends=True)
