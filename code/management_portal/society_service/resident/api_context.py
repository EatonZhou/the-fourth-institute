"""Pass the complete, ordered delivery snapshot to a stateless Model API."""
from management_portal.execution.providers.codex.history import response_items_from_segments
from management_portal.execution.context.seed import is_context_turn_input

from ..domain_ports import execution_port


def api_history(resident_id: str, message_id: str, *, turn_starts: list[int] | None = None) -> list[dict]:
    snapshot = execution_port.delivery_context_snapshot(resident_id, message_id=message_id)
    items = []
    previous_turn = ""
    for segment in snapshot["segments"]:
        metadata = segment.get("metadata") or {}
        # The current invocation supplies Portal's system instructions. The
        # captured copies are audit evidence, not past conversational turns.
        if metadata.get("source") == "system_context" and metadata.get("kind") == "system_instructions":
            continue
        message = metadata.get("message") or {}
        if turn_starts is not None and message.get("message_id") and is_context_turn_input(segment):
            turn = segment.get("provider_turn_id") or ""
            if not turn or turn != previous_turn:
                turn_starts.append(len(items))
            previous_turn = turn
        items.extend(response_items_from_segments([segment]))
    return items
