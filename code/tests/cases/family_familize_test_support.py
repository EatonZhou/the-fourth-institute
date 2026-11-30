"""Shared fixtures and builders for family familize."""

from __future__ import annotations

import pytest
from management_portal.society_service import resident_intake_domain
from tests.cases.isa_test_support import ok
from tests.cases.lineage_lifecycle_test_support import (  # noqa: F401 - lineage is a fixture
    future_creation_store,
    graph,
    lineage,
    resident,
)


@pytest.fixture
def charters(monkeypatch):
    sent = []
    monkeypatch.setattr(
        resident_intake_domain, "deliver_resident_message_content",
        lambda resident_id, actor, content, **options: sent.append(
            (resident_id, content, options.get("activation_policy", ""), actor),
        ) or {},
    )
    return sent
