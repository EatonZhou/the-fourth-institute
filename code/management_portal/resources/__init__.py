from .errors import GitCheckoutRequired, ResourceOperationError, ResourceVersionConflict


__all__ = [
    "ResourceService",
    "GitCheckoutRequired",
    "ResourceOperationError",
    "ResourceVersionConflict",
    "get_resource_service",
]


def __getattr__(name: str):
    # Port binding below does not instantiate the service or open its stores.
    if name == "get_resource_service":
        from .runtime import get_resource_service

        return get_resource_service
    if name == "ResourceService":
        from .service import ResourceService

        return ResourceService
    raise AttributeError(name)


# Resource users need the cross-owner ports. A session-only Router never imports
# this package; keep its identity path independent of resource/execution code.
from management_portal.resource_composition import install_resource_and_permission_ports

install_resource_and_permission_ports()
