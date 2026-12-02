from __future__ import annotations

from typing import Any

from .config import society_service_mode, society_service_socket  # Public configuration accessors.
from .transport import (
    LineageConflictError,
    SocietyServiceBusy,
    SocietyServiceClient,
    SocietyServiceUnavailable,
)

from .service_access import bind_local_service, get_society_service


def _local_service() -> Any:
    from .server import LocalSocietyService
    return LocalSocietyService()


bind_local_service(_local_service)


__all__ = [
    "LineageConflictError",
    "SocietyServiceBusy",
    "SocietyServiceClient",
    "SocietyServiceUnavailable",
    "get_society_service",
]
