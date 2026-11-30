"""Shared test fixtures for family chat preferences."""

import pytest
from management_portal.society_service.resident import record_domain as resident_record_domain
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import lineage, charters, future_creation_store, resident  # noqa: F401


@pytest.fixture
def family_chat(lineage, charters):
    member = resident(lineage, 'Member')
    result = ok('Familize', {'lineage_id':lineage, 'resident_ids':[member]})
    return resident_record_domain.find_resident(result['facade_resident_id']), member
