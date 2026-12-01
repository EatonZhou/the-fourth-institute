"""Shared test fixtures for family reassign."""

from __future__ import annotations
from tests.support.family_test_support import set_role
from management_portal.society_service.family import roster
import pytest
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, domain as resident_domain, protocol as resident_protocol
from tests.support.isa_test_support import run
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401
from tests.support.resident_creation_test_support import _new_session_payload, future_creation_store


_REAL_VALIDATE_RELAY = family_facade.validate_relay


def _register(title):
    record = resident_domain.register_resident(_new_session_payload(title), "sample_admin")
    resident_protocol.change_resident_state(record["resident_id"], "sample_admin", state_domain="intake", transition="close")
    return record["resident_id"]


def _stored(resident_id, message_id):
    return resident_conversation_stream.get_repository().message(resident_id, message_id)


@pytest.fixture
def family(delivery_resident, monkeypatch):
    """A facade whose request from sample_admin went to the design member instead of the debug one."""

    wrong = delivery_resident["resident_id"]
    right = _register("family 设计")
    steward = _register("Family · steward")
    facade = _register("Family 门面")
    set_role(facade, family_id="fbi_reassign001", actor="sample_admin")
    members = {wrong, right}
    monkeypatch.setattr(family_facade, "family_member_ids", lambda record: set(members))
    monkeypatch.setattr(family_facade, "family_steward_id", lambda record: steward)
    # Only the facade has relay targets; any other record with some would count as a facade, and an
    # info sent to the steward would then be forwarded to it again.
    monkeypatch.setattr(roster, "relay_target_ids",
                        lambda record: sorted({*members, steward}) if record.get("resident_id") == facade else [])
    monkeypatch.setattr(family_facade, "relay_target_ids", roster.relay_target_ids)
    marks = {}
    monkeypatch.setattr(family_facade, "validate_relay", lambda business_ref, actor: marks.get(business_ref))
    told = []
    monkeypatch.setattr(family_facade, "tell_steward", lambda *args, **options: told.append((args, options)))

    def ask(text, *, quote=None):
        request = run("DeliverMessage", {"resident_id": facade, "message": {
            "content_parts": [{"type": "text", "text": text}], **({"quote": quote} if quote else {})}}, actor="sample_admin").raise_for_error()["message_id"]
        mark = family_facade.relay_mark(facade, request)
        marks[mark] = (facade, request)
        resident_protocol.deliver_resident_input({"resident_id": wrong, "message": {
            "message_id": f"msg_{request[-12:]}0000", "role": "user",
            "content_parts": _stored(facade, request)["content_parts"]}},
            "sample_admin", delivery_context=resident_protocol.ResidentDeliveryContext(business_ref=mark))
        return request

    return {"facade": facade, "wrong": wrong, "right": right, "steward": steward, "members": members,
            "ask": ask, "told": told}
