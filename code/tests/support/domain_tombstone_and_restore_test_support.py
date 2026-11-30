"""Shared test fixtures for domain tombstone and restore."""

from __future__ import annotations
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.service import ResourceService
from management_portal.society_service import resource_client


R = 'resident_111111111111'


L = 'lineage_222222222222'


W = 'workspace_333333333333'


T0 = '2026-10-07T00:00:00Z'


T1 = '2026-10-07T00:01:00Z'


T2 = '2026-10-07T00:02:00Z'


def descriptor(rid, *, deleted=False, time=T1):
    return {'schema': 'tfi.collaboration-descriptor.v2', 'resource_id': rid,
            'title': 'old snapshot', 'attributes': {'retained': True},
            'status': 'deleted' if deleted else 'active', 'updated_at': time,
            'deleted_at': time if deleted else '',
            'relations': [{'kind': 'resident', 'target_id': R}] if rid == W else []}


@pytest.fixture
def projection(monkeypatch):
    from management_portal import permission_system
    descriptors, registry = CollaborationDescriptorStore(), get_registry_store()
    # What the permission system is told about each saved descriptor.
    permissions = Mock(return_value=False)
    monkeypatch.setattr(permission_system, 'sync_resource', permissions)
    from management_portal.workbench.integration import resource_index_backend as backend
    from management_portal.workbench.integration.resource_index_registries import CollaborationRegistryAdapter
    index = backend.ResourceIndexService(store=backend.IndexStore(),
        adapters=[CollaborationRegistryAdapter()], start_worker=False)
    index.adapter_layer._on_projection_changed = None
    service = ResourceService(collaboration_store=descriptors, index_provider=index)
    return SimpleNamespace(service=service, descriptors=descriptors, registry=registry, permissions=permissions)


def live_lineage_projection(lineage_id):
    from management_portal.society_service.state_store import get_lineage_data_store
    from management_portal.society_service.lineage.catalog import LineageCatalog
    from tests.support.lineage_catalog_test_support import _lineage_definition
    catalog = LineageCatalog(get_lineage_data_store())
    catalog.upsert(_lineage_definition(lineage_id=lineage_id, updated_at=T1))
    return resource_client._lineage_resource_projection(catalog.get(lineage_id))
