from __future__ import annotations

import logging
from typing import Any

from .contracts import ResidentTerminalFact
from .ports import LineageRuntimePorts

LOGGER = logging.getLogger(__name__)


def _chatroom_terminal(fact: ResidentTerminalFact) -> dict[str, Any]:
    """Bring a Chatroom delivery's reply back as soon as its input ends (decision_a6bebf4ac283).

    Chatroom reads finish the same delivery when this wake-up is lost, so a
    failure here never fails the terminal fact itself.  Features declare the
    inputs they deliver (portal_features ``resident.inputs``).
    """

    business_ref = str(fact.business_ref or "")
    try:
        from management_common import feature_contributions

        for _feature, delivered in feature_contributions.contributions("resident.inputs"):
            if business_ref.startswith(delivered.BUSINESS_REF_PREFIX):
                return delivered.handle_resident_terminal(
                    business_ref=fact.business_ref,
                    resident_id=fact.resident_id,
                    message_id=fact.message_id,
                )
    except Exception:  # noqa: BLE001 - the feature's own reads finish the delivery later
        LOGGER.warning("the end of input %s of %s did not reach its feature", fact.message_id,
                       fact.resident_id, exc_info=True)
        return {}
    return {}


class LineageBackendRuntimeAdapter:
    """Bind stable runtime ports to the authoritative Lineage engine."""

    @staticmethod
    def _backend() -> Any:
        from ..lineage import domain as lineage_domain

        return lineage_domain

    def consume_terminal(
        self,
        fact: ResidentTerminalFact,
    ) -> dict[str, Any]:
        fact.validate()
        if fact.terminal_status == "completed":
            from ..resident_context import work_summary

            work_summary.record_completed_work_round(fact.resident_id, fact.message_id)
        elif fact.terminal_status == "failed":
            from ..family import recovery as family_recovery
            family_recovery.route_task_failed(fact.resident_id, fact.message_id)
        result = self._backend().handle_resident_message_terminal(
            fact.resident_id,
            fact.actor,
            fact.message_id,
            completed_at=fact.completed_at,
            lineage_id=fact.lineage_id,
            terminal_status=fact.terminal_status,
        )
        resident_observers = (
            self._backend().dispatch_resident_terminal_observers(
                fact.resident_id,
                fact.message_id,
                terminal_status=fact.terminal_status,
                completed_at=fact.completed_at,
                exclude_lineage_ids=(
                    {fact.lineage_id} if fact.lineage_id else None
                ),
            )
        )
        result = dict(result or {})
        result["resident_observers"] = resident_observers
        chatroom = _chatroom_terminal(fact)
        if chatroom:
            result["chatroom"] = chatroom
        return result

    def poll_all(self) -> dict[str, Any]:
        return self._backend().poll_all_lineage_system_events()


def build_backend_runtime_ports() -> LineageRuntimePorts:
    adapter = LineageBackendRuntimeAdapter()
    return LineageRuntimePorts(
        resident_terminals=adapter,
        system_events=adapter,
    )
