"""Shared test fixtures for personal assistant."""

from __future__ import annotations
import pytest
from management_portal.society_service import principal_hierarchy_domain
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401
from tests.support.family_familize_test_support import charters  # noqa: F401


@pytest.fixture
def personal(future_creation_store, charters):
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    return ama, assistant
