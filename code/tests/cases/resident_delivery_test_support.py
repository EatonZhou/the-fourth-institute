"""Shared fixtures and builders for resident delivery receipts."""

from __future__ import annotations

import pytest
from management_portal.society_service import resident_domain, resident_protocol
from management_portal.society_service import project_folders
from tests.cases.isa_test_support import reset_kernels
from tests.cases.resident_creation_test_support import (  # noqa: F401 - fixture
    _new_session_payload,
    future_creation_store,
)


REAL_DELIVER_RESIDENT_INPUT = resident_protocol.deliver_resident_input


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
