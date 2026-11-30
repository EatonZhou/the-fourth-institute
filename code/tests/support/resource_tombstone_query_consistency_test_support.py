"""Shared test fixtures for resource tombstone query consistency."""

from tests.support.runtime_configuration_support import configure_runtime
import socket
import subprocess
from types import SimpleNamespace
import pytest
from management_portal.workbench.integration import resource_index_backend as backend
from management_portal.workbench.integration import resource_index_registries
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import (
    COLLABORATION_DESCRIPTOR_SCHEMA, CollaborationDescriptorStore,
)
from management_portal.resources.providers import collaboration
from management_portal.resources.registration import ResourceRegistrationStore
from tests.support.registry_support import write_projects


ACTOR = "fixture-query-owner"


OTHER = "fixture-query-outsider"


PROJECT = "FixtureQuery"


OTHER_PROJECT = "FixtureOther"


@pytest.fixture
def query_owner(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("query fixture forbids network and real Provider processes")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    configure_runtime(component='resource' if str('0') == '1' else '')
    descriptors = CollaborationDescriptorStore()
    access = PortalAccessStore()
    write_projects({"projects": [
        {"id": project, "directory": {"owner_id": project}} for project in (PROJECT, OTHER_PROJECT)
    ]})
    access.upsert_user(ACTOR, actor=ACTOR)
    access.upsert_user(OTHER, actor=ACTOR)
    store = backend.IndexStore()
    adapter = resource_index_registries.CollaborationRegistryAdapter()
    store.publish_snapshot(adapter.name, [], {})
    index = backend.ResourceIndexService(store=store, adapters=[adapter], start_worker=False)
    index.adapter_layer._on_projection_changed = None
    resource = ResourceService(
        index_provider=index,
        collaboration_store=descriptors,
        registration_store=ResourceRegistrationStore(),
        resolver_loader=collaboration.install_resolver,
    )
    target = SimpleNamespace(root=tmp_path, descriptors=descriptors, access=access, store=store, index=index, resource=resource)
    # Keep unrelated canonical data present even in an otherwise clean database.
    publish(target, "resident_040418500001", "Unrelated Resident")
    yield target
    index.adapter_layer.stop()


def publish(target, resource_id, title, *, project_id=PROJECT):
    if resource_id.startswith(("resident_", "lineage_")):
        from tests.support.canonical_domain_fixture import canonical_projection
        projection = canonical_projection(resource_id, title=title, project_id=project_id)
        target.resource.sync_collaboration_resource(projection["descriptor"])
        return
    if resource_id.startswith("workspace_"):
        # WorkspaceStore owns Workspace identity; Workspaces carry no Project.
        from management_portal.resources.workspace.store import get_workspace_store
        get_workspace_store().ensure(resource_id, str(target.root / resource_id), title=title)
        return
    target.resource.sync_collaboration_resource(
        {"schema": COLLABORATION_DESCRIPTOR_SCHEMA, "resource_id": resource_id, "title": title, "status": "active", "project_ids": [project_id]},
    )
