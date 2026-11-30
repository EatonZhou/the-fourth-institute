"""Shared test fixtures for agent data store."""

from __future__ import annotations


AT = "2026-08-23T00:00:00Z"


def _chat(
    message_id: str,
    role: str,
    text: str,
    *,
    author_id: str = "",
    created_at: str = AT,
    reply_to_message_id: str = "",
) -> dict[str, object]:
    message: dict[str, object] = {
        "message_id": message_id,
        "role": role,
        "content_parts": [{"type": "text", "text": text}],
        "created_at": created_at,
    }
    if author_id:
        message["author_id"] = author_id
    if reply_to_message_id:
        message["reply_to_message_id"] = reply_to_message_id
    return message
