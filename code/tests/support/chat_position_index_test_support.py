"""Shared test fixtures for chat position index."""

from __future__ import annotations


def _message(identity: str, role: str = "user", text: str = "text") -> dict:
    return {"message_id": identity, "role": role,
            "content_parts": [{"type": "text", "text": text}],
            "created_at": "2026-10-12T00:00:00Z"}
