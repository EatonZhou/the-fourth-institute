from __future__ import annotations

from .config import resource_service_mode
from .providers import (
    install_mutation_providers,
    install_resolvers,
)
from .registration import ResourceRegistrationStore
from .service import ResourceService
from .service_ports import service_ports


_SERVICES: dict[str, object] = {}


def create_local_resource_service() -> ResourceService:
    from .providers import provider_plugins
    provider_plugins()  # Deployed declarations must be importable before accepting work.
    return ResourceService(
        index_provider=_portal_index,
        resolver_loader=install_resolvers,
        mutation_provider_loader=install_mutation_providers,
        registration_store=ResourceRegistrationStore(),
    )


def get_resource_service():
    service = _SERVICES.get("process")
    if service is None:
        mode = resource_service_mode()
        if mode == "client":
            from .transport import ResourceServiceClient

            service = ResourceServiceClient()
        elif mode == "local":
            service = create_local_resource_service()
        else:
            raise RuntimeError(f"unsupported ResourceService mode: {mode}")
        service = _SERVICES.setdefault("process", service)
    return service


def _portal_index():
    return service_ports().resource_index()


def readonly_index_snapshot():
    """Read the installed index through its owner without starting a service."""
    return service_ports().readonly_index_snapshot()
