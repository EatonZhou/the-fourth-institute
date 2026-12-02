"""Choose Society's configured transport; the package entry point supplies the local host."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .config import society_service_mode, society_service_socket
from .transport import SocietyServiceClient

_CLIENT: SocietyServiceClient | None = None


def _configured_local_client():
    # An already-running Society host has assembled its domain ports.
    from .local_dispatch import LocalDomainClient
    return LocalDomainClient()


_local_factory: Callable[[], Any] = _configured_local_client


def bind_local_service(factory: Callable[[], Any]) -> None:
    global _local_factory
    _local_factory = factory


def get_society_service() -> Any:
    global _CLIENT
    if society_service_mode() == "local":
        return _local_factory()
    if _CLIENT is None:
        _CLIENT = SocietyServiceClient(society_service_socket())
    return _CLIENT
