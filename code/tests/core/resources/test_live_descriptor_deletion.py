"""Descriptor reads, retries and deletion constraints."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_common.state import deletions
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore, descriptor_resource_record
from management_portal.resources.service import ResourceService


RID = "resident_0123456789ab"


def test_committed_deletion_hides_descriptors_before_async_cleanup():
    store = CollaborationDescriptorStore()
    descriptor = store.put({"resource_id": RID, "project_ids": ["demo"], "attributes": {"backend": "native"}})
    record = descriptor_resource_record(descriptor)
    service = ResourceService(collaboration_store=store)
    assert {"status", "deleted_at"}.isdisjoint(descriptor)
    assert {"status", "deleted_at"}.isdisjoint(record["attributes"])
    assert store.list("resident") == [descriptor]
    assert store.resident_descriptors([RID])[RID] == descriptor
    assert service._collaboration_descriptors([record])[0]["attributes"] == record["attributes"]
    with store._registry.database.transaction() as conn:
        deletions.record(conn, "resident", RID, cause="retire", deleted_by="test")
    assert store._registry.get("resident", RID)  # Async cleanup is deliberately pending.
    assert store.list("resident") == store.readonly_lists("resident")["resident"] == []
    assert store.resident_descriptors([RID]) == {}
    assert service._collaboration_descriptors([record]) == []
    with pytest.raises(KeyError):
        service.get(RID)
    with pytest.raises(PermissionError):
        store.put({"resource_id": RID, "title": "replay"})


@pytest.mark.parametrize("fields", [{"status": "active"}, {"deleted_at": ""},
                                    {"attributes": {"status": "deleted"}}, {"attributes": {"deleted_at": ""}}])
def test_sync_rejects_lifecycle_fields_before_any_owner_write(fields):
    service = ResourceService()
    with pytest.raises(ValueError):
        service.sync_collaboration_resource({"resource_id": RID, **fields}, domain_identity="society-service")


def test_live_producer_retry_and_deletion_with_an_unflushed_source(monkeypatch):
    from management_portal.resources import service_collaboration
    from management_portal import permission_system

    # Society owns validation of a live event against the canonical row. Exercise
    # the boundary with its new event shape and the real registry transaction.
    ports = SimpleNamespace(projection_transaction=lambda *_: nullcontext(None),
                            live_projection=lambda descriptor, *_: descriptor)
    monkeypatch.setattr(service_collaboration, "society", lambda: ports)
    monkeypatch.setattr(permission_system, "sync_resource", lambda *_args, **_kwargs: False)
    store = CollaborationDescriptorStore()
    index = Mock()
    service = ResourceService(collaboration_store=store, index_provider=index)
    doc = {"resource_id": RID, "updated_at": "2026-04-01T00:00:00Z"}
    first = service.sync_collaboration_resource(doc, domain_identity="society-service")
    revisions = store._registry.revisions(["resident", "domain_live_sources"])
    assert service.sync_collaboration_resource(doc, domain_identity="society-service") == first
    assert revisions == store._registry.revisions(["resident", "domain_live_sources"])
    assert store._registry.get("domain_live_sources", RID) == first["descriptor"]
    assert index.project_updated.call_count == 2
    with store._registry.database.transaction() as conn:
        deletions.record(conn, "resident", RID, cause="retired", deleted_by="test")
    for late in (doc, {**doc, "title": "late event"}):
        with pytest.raises(PermissionError):
            service.sync_collaboration_resource(late, domain_identity="society-service")
    assert revisions == store._registry.revisions(["resident", "domain_live_sources"])
