"""Shared fixtures and builders for family familize."""

from __future__ import annotations

import pytest
from management_portal.society_service.resident import intake_domain as resident_intake_domain
from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import future_creation_store, graph, lineage, resident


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
