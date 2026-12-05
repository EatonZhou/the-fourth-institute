"""Authorization fallback when the active scheme maps no unique resource slot."""
from types import SimpleNamespace

from management_portal import permission_system
from management_portal.society_service.resident import access_scope


def test_unmapped_parameter_keeps_domain_action(monkeypatch):
    scheme = SimpleNamespace(slots=lambda name: [])
    monkeypatch.setattr(permission_system, "active", lambda: SimpleNamespace(current=lambda: (scheme, None, None)))
    assert access_scope.action_for_parameter("GetResident", "resident_id") == "GetResident"
