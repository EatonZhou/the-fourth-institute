"""Composition root for native Agent backends; callers consume declarations.

Native SDKs, route parsing and model constraints stay behind these adapters.
Adding a backend must not add provider tests to Resident or ExecutionRuntime.
"""
import logging
from collections import UserDict
from collections.abc import MutableMapping
from dataclasses import fields, replace
from importlib import import_module
from typing import Any

from ..harness.capability_names import SUBAGENTS
from .declarations import (
    DECLARATIONS, DEFAULT_DECLARATIONS, ProviderDeclaration,
    CODEX_CONFIGURATION_SCHEMA as CODEX_CONFIGURATION_SCHEMA, KIMI_LOGIN_SCHEMA as KIMI_LOGIN_SCHEMA,
    NATIVE_LOGIN as NATIVE_LOGIN,
    NATIVE_COMMANDS as NATIVE_COMMANDS, PROVIDER_KINDS as PROVIDER_KINDS,
    initial_instructions_transport_for as initial_instructions_transport_for, provider_name as provider_name,
)
from .session_features import session_features_enabled

LOGGER = logging.getLogger(__name__)


class AgentProvider(ProviderDeclaration):
    def _route_takes_images(self, route: str) -> bool:
        if self.catalog_module or self.route_image_support:
            return super()._route_takes_images(route)
        hook = self._account_hook("route_takes_images")
        return hook(route) if hook else True

    def advertised_account_kinds(self, kinds: tuple[str, ...]) -> tuple[str, ...]:
        if "subscription_login" in kinds and not self.supports_platform():
            kinds = tuple(kind for kind in kinds if kind != "subscription_login")
        if "service" in kinds and self.shared_service_hook:
            configured = self._adapter_class(self.shared_service_hook, "")
            if not configured():
                kinds = tuple(kind for kind in kinds if kind != "service")
        return kinds

    @property
    def api_upstream_protocols(self):
        from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
        return (AIProviderRegistry.harness_upstream_protocols(self.api_protocol)
                if self.api_protocol_conversion else (self.api_protocol,))

    def supports_api(self, entry):
        from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
        offered = AIProviderRegistry.harness_protocols(entry)
        return not self.api_protocol or any(p in offered for p in self.api_upstream_protocols)

    def allows_subagents(self, options: Any) -> bool:
        """Whether a turn with these runtime options lets the model start subagents."""

        value = options.get("allow_subagents", self.subagents_by_default) if isinstance(options, dict) else False
        return SUBAGENTS in self.harness and value is not False

    def upstream_for(self, route: str = "") -> str:
        """The service this route sends its model requests to."""

        if not self.catalog_module:
            hook = self._account_hook("route_upstream")
            return (hook(route) if hook else "") or self.upstream
        try:
            return str(self.catalog(route).get("upstream_provider") or self.upstream)
        except (KeyError, ValueError):  # an unknown or disabled route keeps the Provider's own service
            return self.upstream
        except Exception:  # noqa: BLE001 - an unreadable catalog keeps the Provider's own service
            LOGGER.warning("%s route %r catalog unreadable; using %s", self.provider, route, self.upstream, exc_info=True)
            return self.upstream

    @property
    def subscription_profile_reader(self):
        return self._account_hook("read_subscription_profile")

    def _account_hook(self, name: str):
        """A route-level answer from a Provider without a catalog module, if its account adapter gives one."""

        if not self.account_adapter:
            return None
        return getattr(self._adapter_class(self.account_adapter, 'management_portal.execution.accounts.adapters'), name, None)

    def runtime_adapter(self):
        return self._adapter_class(self.options_adapter, 'management_portal.execution.native.options')()

    def self_started_usage_counter(self):
        """The function counting the turns the Provider takes on its own, ``None`` when it takes none."""

        if not self.self_started_usage:
            return None
        module, _, name = self.self_started_usage.rpartition(".")
        return getattr(import_module(module), name)

    def runtime_capabilities(self) -> dict[str, Any]:
        return {**self.runtime_adapter().capabilities(self), "native_questions": self.native_questions,
                "session_model_default": self.session_model_default}

    def backend_class(self):
        module, _, name = self.adapter.rpartition(".")
        return getattr(import_module(module), name)

    def build_backend(self):
        return self.backend_class()()

    def capability_catalog(self, route: str = "") -> dict[str, Any]:
        """Passive capability facts; native discovery belongs to the catalog owner."""
        if self.catalog_module:
            return super().capability_catalog(route)
        return self.catalog(route)

    def catalog(self, route: str = "") -> dict[str, Any]:
        if not self.catalog_module:
            from ..accounts import adapters as account_adapters
            adapter = getattr(account_adapters, self.account_adapter)()
            return adapter.catalog(adapter.resolve(route, {}))
        return import_module(self.catalog_module).catalog(route or self.unqualified_route())

    def routes(self) -> list[dict[str, Any]]:
        return import_module(self.catalog_module).routes() if self.catalog_module else []

    def validate_settings(self, route: str, model: str, effort: str = "") -> tuple[str, str]:
        catalog = self.catalog(route)
        model = model or catalog.get("default_model", "")
        if model not in catalog.get("models", ()):
            raise ValueError(f"Model {model!r} is not enabled for {self.label}")
        if effort and effort not in catalog.get("efforts_by_model", {}).get(model, []):
            raise ValueError(f"Effort {effort!r} is not supported for {model!r}")
        return model, effort


class RuntimeDeclarations(MutableMapping):
    """Expose runtime methods for built-ins and preserve registered overrides."""
    def __init__(self, builtins):
        self.builtins = builtins

    def __getitem__(self, name):
        value = DECLARATIONS[name]
        return self.builtins[name] if value is DEFAULT_DECLARATIONS.get(name) else value

    def __setitem__(self, name, value):
        if name in self.builtins and value is self.builtins[name]:
            value = DEFAULT_DECLARATIONS[name]
        DECLARATIONS[name] = value

    def __delitem__(self, name):
        del DECLARATIONS[name]

    def __iter__(self):
        return iter(DECLARATIONS)

    def __len__(self):
        return len(DECLARATIONS)


class ProviderCatalog(UserDict):
    """Keep menus and admission in step with the atomically selected runtime."""
    def __init__(self, definitions):
        self.data = RuntimeDeclarations(definitions)
        self.previous = {name: replace(p, session_commands=(), **p.previous_session_settings)
                         for name, p in definitions.items()}
        self.original = definitions

    def supports_paid_session_credits(self, name: str) -> bool:
        provider = self.declaration(name)
        return bool(provider and provider.paid_session_credits)

    def declaration(self, name: str) -> AgentProvider | None:
        """Read the registered adapter declaration without inspecting the active runtime."""
        return self.data.get(name)

    def __getitem__(self, name):
        definition = self.data[name]
        if self.original.get(name) is definition and not session_features_enabled(name):
            definition = self.previous[name]
        return definition


AGENT_PROVIDERS = ProviderCatalog({
    name: AgentProvider(**{field.name: getattr(spec, field.name) for field in fields(spec)})
    for name, spec in DEFAULT_DECLARATIONS.items()
})
