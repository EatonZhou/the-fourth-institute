"""Shared test fixtures for quote replies."""

from __future__ import annotations
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, domain as resident_domain
from tests.support.resident_creation_test_support import _new_session_payload


def _register(title):
    return resident_domain.register_resident(_new_session_payload(title), "sample_admin")


def _text(text):
    return {"content_parts": [{"type": "text", "text": text}]}


def _say(resident_id, message_id, text, *, role="agent", author_id="", **fields):
    resident_conversation_stream.get_repository().append_message(resident_id, {
        "message_id": message_id, "role": role, "author_id": author_id or resident_id,
        "created_at": "2026-10-06T01:00:00Z", "content_parts": [{"type": "text", "text": text}], **fields,
    }, activated_at="2026-10-06T01:00:00Z")


def _stored(resident_id, message_id):
    return resident_conversation_stream.get_repository().message(resident_id, message_id)
