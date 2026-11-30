"""Calls whose implementation is selected by the Portal composition root."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, ContextManager, Protocol


class InvocationAssociations(Protocol):
    def list_namespace(self, namespace: str) -> list[dict[str, Any]]: ...
    def get(self, actor: str, namespace: str, key: str) -> dict[str, Any] | None: ...
    def put(self, actor: str, namespace: str, key: str, value: Mapping[str, Any]) -> Any: ...
    def remove(self, actor: str, namespace: str, key: str) -> Any: ...
    def association_lock(self, actor: str, namespace: str, key: str) -> ContextManager[None]: ...


class ValidationSupervisor(Protocol):
    def register_provider_validation(self, provider: str, name: str, seconds: float) -> str: ...
    def set_validation_stage(self, attempt: str, stage: str) -> Any: ...
    def finish_validation(self, attempt: str) -> Any: ...


class UsageRootsReader(Protocol):
    def __call__(self, *, actor: str) -> dict[str, dict[str, str]]: ...


@dataclass(frozen=True)
class RuntimePorts:
    invocation_associations: Callable[[], InvocationAssociations]
    validation_supervisor: Callable[[], ValidationSupervisor]
    usage_roots: UsageRootsReader


_ports: RuntimePorts | None = None


def install(ports: RuntimePorts) -> None:
    global _ports
    if _ports is not None and _ports != ports:
        raise RuntimeError("Portal runtime ports already installed")
    _ports = ports


def _require_ports() -> RuntimePorts:
    if _ports is None:
        raise RuntimeError("Portal runtime ports have not been assembled")
    return _ports


def invocation_associations() -> InvocationAssociations:
    return _require_ports().invocation_associations()


def validation_supervisor() -> ValidationSupervisor:
    return _require_ports().validation_supervisor()


def visible_resident_usage_roots(*, actor: str) -> dict[str, dict[str, str]]:
    return _require_ports().usage_roots(actor=actor)
