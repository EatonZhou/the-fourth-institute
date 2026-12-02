from __future__ import annotations

from .family import facade
from .domain_ports import family_relay_port, family_template_port
from .templates import familize
from . import execution_client, project_domain, resource_client; from .lineage import failure_notifications as lineage_failure_notifications
from .domain_ports import bind_domain_ports
from .resident import domain_host as resident_domain_host
from .resident.lineage_host import ResidentLineageHost


def configure_default_domain_ports() -> None:
    family_relay_port.bind(facade)
    family_template_port.bind(familize)
    bind_domain_ports(
        resource=resource_client,
        execution=execution_client,
        project=project_domain,
        resident=resident_domain_host.ResidentDomainHost(),
        resident_lineage=ResidentLineageHost(),
        failure_notifications=lineage_failure_notifications,
    )
