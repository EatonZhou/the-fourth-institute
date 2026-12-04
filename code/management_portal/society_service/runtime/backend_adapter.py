from __future__ import annotations

from typing import Any

from .contracts import ResidentTerminalFact
from .ports import LineageRuntimePorts

def _chatroom_terminal(fact: ResidentTerminalFact) -> dict[str, Any]:
    """Deliver a terminal observation to the feature that owns the input."""
    business_ref = str(fact.business_ref or "")
    from management_common import feature_contributions
    for _feature, delivered in feature_contributions.contributions("resident.inputs"):
        if business_ref.startswith(delivered.BUSINESS_REF_PREFIX):
            return delivered.handle_resident_terminal(
                business_ref=fact.business_ref,
                resident_id=fact.resident_id,
                message_id=fact.message_id,
            )
    return {}


class LineageBackendRuntimeAdapter:
    """Bind stable runtime ports to the authoritative Lineage engine."""

    @staticmethod
    def _backend() -> Any:
        from ..lineage import domain as lineage_domain

        return lineage_domain

    def consume_terminal(self, task_id: str):
        from .. import terminal_outbox
        return terminal_outbox.consume(task_id)

    def poll_all(self) -> dict[str, Any]:
        return self._backend().poll_all_lineage_system_events()


def build_backend_runtime_ports() -> LineageRuntimePorts:
    adapter = LineageBackendRuntimeAdapter()
    return LineageRuntimePorts(
        resident_terminals=adapter,
        system_events=adapter,
    )
