"""Shared test fixtures for effect recovery artifacts."""

from management_common.principal.principal_core import OperationIdentity
from management_portal.society_service.lineage import primitives as lineage_primitives


def activation(actor="CASE-A"):
    return lineage_primitives.EffectInvocation(id="invocation_recovery", activation=lineage_primitives.LineageEvent(
        id="event_recovery", type="manual.triggered", payload={},
        identity=OperationIdentity.for_actor(actor).to_dict()))
