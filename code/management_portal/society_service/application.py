from __future__ import annotations

from . import execution_client, followup_handlers, project_domain, resource_client
from .domain_ports import (
    bind_domain_ports,
    family_relay_port,
    relay_reconciliation_port,
    family_template_port,
    followup_port,
    graph_retirement_port,
    program_dispatch_port,
    resident_delivery_port,
)
from .family import facade
from .graph import retirement
from .lineage import domain as lineage_domain, failure_notifications as lineage_failure_notifications
from .resident import delivery_work, domain_host as resident_domain_host
from .resident.lineage_host import ResidentLineageHost
from .templates import familize


def configure_default_domain_ports() -> None:
    from . import relay_domain

    program_dispatch_port.bind(lineage_domain)
    graph_retirement_port.bind(retirement)
    followup_port.bind(followup_handlers)
    resident_delivery_port.bind(delivery_work)
    family_relay_port.bind(facade)
    relay_reconciliation_port.bind(relay_domain)
    family_template_port.bind(familize)
    bind_domain_ports(
        resource=resource_client,
        execution=execution_client,
        project=project_domain,
        resident=resident_domain_host.ResidentDomainHost(),
        resident_lineage=ResidentLineageHost(),
        failure_notifications=lineage_failure_notifications,
    )
