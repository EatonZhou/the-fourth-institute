"""Read the latest eligible failure and its recorded recovery budget."""
from typing import Any, Mapping
from . import conversation_stream as resident_conversation_stream, input_checkpoints as resident_input_checkpoints

MAX_RECOVERY_ATTEMPTS = 2


def latest_failed_input(record: Mapping[str, Any]) -> dict[str, Any]:
    """Only the latest round is eligible for automatic restart recovery."""
    entries = resident_input_checkpoints.checkpoints(record)
    if not entries:
        return {}
    entry = entries[-1]
    try:
        state = resident_conversation_stream.get_repository().input_state(
            str(record["resident_id"]), str(entry["message_id"]),
        )
    except KeyError:
        return {}
    return {**entry, "input_state": state} if state.get("state") == "failed" else {}


def recovery_entry(record: Mapping[str, Any], message_id: str) -> dict[str, Any]:
    return dict((record.get("work_recovery") or {}).get(message_id) or {})
