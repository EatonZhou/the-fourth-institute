"""Bind the declared Workbench resource to its installed owner."""

from management_portal.resources.service_ports import service_ports


def install_resolver(service):
    return service_ports().install_workbench_resolver(service)


def install_mutation_provider(service):
    return service_ports().install_workbench_mutation_provider(service)
