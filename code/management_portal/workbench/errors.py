"""Shared failure contract for Workbench storage, validation and execution."""
from management_portal.resources import ResourceOperationError


class ProjectionError(ResourceOperationError):
    pass
