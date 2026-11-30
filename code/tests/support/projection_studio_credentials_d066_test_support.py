"""Shared test fixtures for projection studio credentials d066."""

from __future__ import annotations
from types import SimpleNamespace
import pytest
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401


WORKBENCH = "workbench_111111111111"


@pytest.fixture
def prepared_runtime(delivery_resident, monkeypatch):
    from management_portal import society_service
    from management_portal.permission_system.facts import Fact
    from management_portal.society_service import contracts, server; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    from management_portal.society_service.transport import SocietyServiceClient
    from tests.support.permission_test_support import enable
    recipient = delivery_resident["resident_id"]
    permissions = enable(monkeypatch)
    owner = "studio-owner"
    permissions.users(owner, category="intern")
    scope = {"project": "StudioPrivate", "lineage": "lineage_222222222222"}
    permissions.place(Fact("project", "StudioPrivate"),
                       Fact("lineage", "lineage_222222222222", {"project": "StudioPrivate"}),
                       Fact("resident", recipient), Fact("workbench", WORKBENCH, scope),
                       Fact("workbench", "workbench_222222222222", scope))
    permissions.grant(owner, recipient, "@message")
    permissions.grant(owner, WORKBENCH, "@contributor")
    assert not permissions.holds(recipient, "@contributor", WORKBENCH)
    assert not permissions.holds(owner, "@contributor", "workbench_222222222222")
    def dispatch(_client, method, params=None, **kwargs):
        assert method == "domain.call"
        operation = contracts.operation_contract(params["domain"], params["name"])
        handler, bound = server._bind_domain_call(params["domain"], params["name"], params["args"], params["kwargs"])
        return server._invoke_domain(operation, handler, bound)
    client = SocietyServiceClient()
    monkeypatch.setattr(SocietyServiceClient, "_request", dispatch)
    monkeypatch.setattr(society_service, "get_society_service", lambda: client)
    return SimpleNamespace(recipient=recipient, owner=owner, permissions=permissions,
                           lineage_id=delivery_resident["lineage_id"],
                           repository=resident_conversation_stream.get_repository())
