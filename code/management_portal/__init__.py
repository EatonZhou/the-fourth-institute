"""Portal services and applications, loaded from the process's source tree."""
from management_common.loaded_modules import track

track()

from management_common.feature_contributions import FeatureContributions, install
from .features import registry as portal_features

install(FeatureContributions(
    read=portal_features.contributions,
    related_types=portal_features.related_types,
    migrate_workflow_script=portal_features.migrate_workflow_script,
    resident_input_variants=portal_features.resident_input_variants,
))

from management_common import portal_runtime_ports


def _invocation_associations():
    from .web.portal_ui_state import get_portal_ui_state_store

    return get_portal_ui_state_store()


def _validation_supervisor():
    from .society_service.transport import SocietyServiceClient

    return SocietyServiceClient(timeout=5).lineage


def _visible_resident_usage_roots(*, actor):
    from .society_service.resource_client import visible_resident_usage_roots

    return visible_resident_usage_roots(actor=actor)


portal_runtime_ports.install(portal_runtime_ports.RuntimePorts(
    invocation_associations=_invocation_associations,
    validation_supervisor=_validation_supervisor,
    usage_roots=_visible_resident_usage_roots,
))

from .isa_composition import install as install_isa

install_isa()
from .resource_composition import install_permission_ports

install_permission_ports()
