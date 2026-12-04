"""Shared fixtures and builders for resident delivery receipts."""

from __future__ import annotations

import pytest
from tests.support import society_publication_test_support as pub
from management_portal.society_service.resident import domain as resident_domain, intake_domain, protocol as resident_protocol
from management_portal.society_service import project_folders
from tests.support.isa_test_support import reset_kernels
from tests.support.resident_creation_test_support import _new_session_payload, future_creation_store


REAL_DELIVER_RESIDENT_INPUT = resident_protocol.deliver_resident_input


def published_delivery(receipt):
    if receipt.get("accepted"):
        resident_id = receipt["resident_id"]
        pub.drain(resident_id)
        result = intake_domain._resident_message_delivery_result(resident_id, receipt["message_id"])
        return {**result, **receipt}
    return receipt


@pytest.fixture
def delivery_resident(future_creation_store, monkeypatch):
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: future_creation_store)
    monkeypatch.setattr(resident_protocol, "deliver_resident_input", REAL_DELIVER_RESIDENT_INPUT)
    reset_kernels()
    record = resident_domain.register_resident(_new_session_payload("Delivery receipt"), "sample_admin")
    resident_protocol.change_resident_state(
        record["resident_id"], "sample_admin", state_domain="intake", transition="close",
    )
    yield record
    reset_kernels()
