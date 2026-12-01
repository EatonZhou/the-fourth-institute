"""Text and timestamps of messages used in Family routing."""
from collections.abc import Mapping
from datetime import datetime, timezone


def text_parts(message):
    for part in message.get("content_parts") or ():
        if isinstance(part, Mapping) and part.get("type") == "text":
            yield str(part.get("text") or "")


def message_time(value):
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


INFO_MARKS = ("held_info", "released_with", "held_info_steward")
