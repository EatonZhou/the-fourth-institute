from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any


CONTENT_FIELDS = (
    'message', 'actual_sent_prompt', 'execution_request', 'input_message',
    'raw_message', 'effective_message', 'fork_context_input',
)


def execution_control_state(value: Mapping[str, Any]) -> dict[str, Any]:
    """Return a Job's content-free scheduling projection; queue items keep a preview."""

    # Project before copying. The queue is rebuilt below and input bodies
    # can contain large execution requests that scheduling never consumes.
    control = copy.deepcopy({k: v for k, v in value.items() if k != "queue" and k not in CONTENT_FIELDS})
    queue = []
    for raw in value.get("queue") or []:
        if not isinstance(raw, Mapping):
            continue
        item = copy.deepcopy({k: v for k, v in raw.items() if k not in CONTENT_FIELDS})
        input_message = raw.get("input_message")
        if isinstance(input_message, Mapping):
            text_parts: list[str] = []
            media_parts: list[dict[str, Any]] = []
            for part in input_message.get("content_parts") or []:
                if not isinstance(part, Mapping):
                    continue
                if part.get("type") == "text":
                    text_parts.append(str(part.get("text") or ""))
                elif part.get("type") in {"image", "file"}:
                    media_parts.append(copy.deepcopy(dict(part)))
            item["conversation_queue_preview"] = {
                "message_id": str(raw.get("user_message_id") or ""),
                "author_id": str(input_message.get("author_id") or ""),
                "enqueued_at": str(
                    raw.get("enqueued_at")
                    or input_message.get("created_at")
                    or ""
                ),
                "content_preview": "\n".join(text_parts).strip()[:500],
                "media_parts": media_parts,
            }
        queue.append(item)
    control["queue"] = queue
    return control
