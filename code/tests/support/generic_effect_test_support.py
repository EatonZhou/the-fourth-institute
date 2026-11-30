"""Shared test fixtures for generic effect."""

from __future__ import annotations
from management_portal.society_service.lineage import primitives as lineage_primitives


TARGET = "resident_bbbbbbbbbbbb"


def invocation(invocation_id="invocation_1", event_id="event_1", **arguments):
    event = lineage_primitives.LineageEvent(
        id=event_id, type="manual.triggered", payload={"prompt": "from the event", "run_id": "run_aaaaaaaaaaaa"},
    )
    return lineage_primitives.EffectInvocation(id=invocation_id, activation=event, arguments=arguments)
