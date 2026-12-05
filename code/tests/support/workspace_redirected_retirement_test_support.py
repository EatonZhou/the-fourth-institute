"""Shared test fixtures for workspace redirected retirement."""

import pytest
from management_portal.resources.directory.identity_lifecycle import rebuild_dependencies
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.workspace_unregistration_test_support import resource_workspace
from tests.support.workspace_rename_test_support import WID


@pytest.fixture
def workspace(resource_workspace):
    resource_workspace.root = resource_workspace.root / 'legacy-layout' / 'registered'
    resource_workspace.root.mkdir(parents=True)
    resource_workspace.store.ensure(WID, str(resource_workspace.root), move=True)
    return resource_workspace


def call(workspace, actor='alice', **options):
    return workspace.call('UnregisterResource', {'resource_id': WID, 'preserve_files': True, **options}, actor=actor)


def prepare(workspace):
    # Isolated installation only, never a production repair or read fallback.
    get_lineage_data_store()
    from management_portal.resources.creation import Creation
    # A normally installed Creation store is part of the retirement evidence;
    # the readonly classifier itself must never initialize missing storage.
    Creation('resident_eeeeeeeeeeee', actor='alice', payload={}, operation_id='install-only')
    with workspace.store.database.transaction() as connection:
        rebuild_dependencies(connection, identities=[])
