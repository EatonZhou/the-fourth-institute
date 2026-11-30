import pytest
from management_portal.society_service.resident import storage as resident_storage

@pytest.mark.parametrize("value", [{"fork_mode": "recent-5"}, {"fork_mode": "5"},
    {"fork_mode": "recent"}, {"fork_mode": "recent", "recent_rounds": True},
    {"fork_mode": "full", "recent_rounds": 2}])
def test_record_owner_rejects_noncanonical_modes(value):
    with pytest.raises(ValueError):
        resident_storage.validate_record_fields(value)
