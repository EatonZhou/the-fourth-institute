"""Shared test fixtures for family recovery."""

from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from tests.support.isa_test_support import run
from tests.support.family_reassign_test_support import family, delivery_resident, future_creation_store  # noqa: F401


def _send(family, text, quote="", actor="sample_admin"):
    message = {"content_parts": [{"type": "text", "text": text}]}
    if quote:
        message["quote"] = {"message_id": quote}
    return run("DeliverMessage", {"resident_id": family["facade"], "message": message}, actor=actor).raise_for_error()["message_id"]


def _record(family):
    return _find_resident(family["facade"])
