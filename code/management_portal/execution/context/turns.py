"""Input boundaries of a retained context window."""
from typing import Any, Mapping, Sequence


def is_context_user_input(item: Mapping[str, Any]) -> bool:
    """Whether the Segment represents user content, including attached info."""
    metadata = item.get("metadata") or {}
    return (
        item.get("segment_type") == "input"
        and str(metadata.get("role") or "user") == "user"
        or item.get("segment_type") == "harness"
        and metadata.get("kind") == "effective_provider_input"
        and metadata.get("role") == "user"
    )


def is_context_turn_input(item: Mapping[str, Any]) -> bool:
    """Held info belongs to its explicit carrier; it cannot start a new turn.

    released_with is written by held-info delivery. Neither missing Provider
    receipts nor an author's identity or message text classify an input.
    """
    metadata = item.get("metadata") or {}
    message = metadata.get("message") or {}
    return is_context_user_input(item) and not message.get("released_with")


def context_turn_starts(segments: Sequence[Mapping[str, Any]]) -> list[int]:
    """Trace boundaries, grouping only inputs with a recorded common turn."""
    starts = []
    previous_turn = ""
    for index, item in enumerate(segments):
        if not is_context_turn_input(item):
            continue
        turn = str(item.get("provider_turn_id") or "")
        if not turn or turn != previous_turn:
            starts.append(index)
        previous_turn = turn
    return starts
