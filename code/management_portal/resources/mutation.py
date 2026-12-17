from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace as replace_provider
from copy import deepcopy
from typing import Any

from .provider_registry import ProviderRegistry


RegisterHandler = Callable[..., dict[str, Any]]
UnregisterHandler = Callable[..., dict[str, Any]]
UpdateHandler = Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class ResourceMutationProvider:
    register: RegisterHandler | None = None
    unregister: UnregisterHandler | None = None
    update: UpdateHandler | None = None
    content_updatable: bool = False
    service_managed_registration: bool = False
    # The domain serializes deletion and may synchronously publish its result
    # back through another ResourceService request. Do not lock across that call.
    owner_managed_unregistration: bool = False
    # Explicit submission ports, installed by the owning optional provider.
    # They are not reachable through generic UpdateResource or action dispatch.
    update_workbench_page: Callable[..., dict[str, Any]] | None = None
    update_workbench_reverse_plan: Callable[..., dict[str, Any]] | None = None
    register_contract: Mapping[str, Any] | None = None
    update_contract: Mapping[str, Any] | None = None
    unregister_preserving_files: UnregisterHandler | None = None


def _copy_contracts(provider):
    return replace_provider(provider, register_contract=deepcopy(provider.register_contract),
                            update_contract=deepcopy(provider.update_contract))


class MutationProviderRegistry(ProviderRegistry):
    """Thread-safe resource-type to mutation-provider registry."""

    def register(
        self,
        resource_types: str | Iterable[str],
        provider: ResourceMutationProvider,
        *,
        replace: bool = False,
    ) -> None:
        values = (
            [resource_types]
            if isinstance(resource_types, str)
            else list(resource_types)
        )
        clean_types = tuple(
            dict.fromkeys(str(value or "").strip() for value in values)
        )
        if not clean_types or any(not value for value in clean_types):
            raise ValueError("at least one resource type is required")
        handlers = (provider.register, provider.unregister, provider.update,
                    provider.update_workbench_page, provider.update_workbench_reverse_plan,
                    provider.unregister_preserving_files)
        if not any(handler is not None for handler in handlers):
            raise TypeError("resource mutation provider requires a handler")
        if any(
            handler is not None and not callable(handler)
            for handler in handlers
        ):
            raise TypeError("resource mutation provider handlers must be callable")
        from .mutation_contracts import prepare_mutation_contract

        contracts = {}
        for operation in ("register", "update"):
            contract = getattr(provider, operation + "_contract")
            if getattr(provider, operation) is None:
                if contract is not None:
                    raise ValueError(f"{', '.join(clean_types)}: {operation} contract requires a handler")
            else:
                if contract is None:
                    raise ValueError(f"{', '.join(clean_types)}: {operation} handler requires a mutation contract")
                contract = prepare_mutation_contract(contract)
            contracts[operation + "_contract"] = contract
        provider = replace_provider(provider, **contracts,
                                    content_updatable=bool(provider.update is not None and provider.content_updatable))
        self._register(clean_types, provider, replace, "resource mutation provider")

    def content_updatable(self, resource_type: str) -> bool:
        """Inspect the flag without copying registration and update schemas for each reference."""
        provider = self._entries().get(resource_type)
        return bool(provider and provider.content_updatable)

    def provider_for(self, resource_type: str) -> ResourceMutationProvider:
        provider = self._entries().get(str(resource_type or "").strip())
        if provider is None:
            raise ValueError(
                f"no mutation provider registered for {resource_type}"
            )
        return _copy_contracts(provider)


def mutation_payload(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("resource registration payload must be an object")
    return dict(value)
