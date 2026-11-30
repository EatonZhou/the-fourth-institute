"""Shared test fixtures for workspace unregistration."""

import pytest
from tests.support.workspace_rename_test_support import workspace as resource_workspace, WID


@pytest.fixture
def workspace(resource_workspace):
    resource_workspace.root = resource_workspace.root / 'registered'
    resource_workspace.root.mkdir()
    resource_workspace.store.ensure(WID, str(resource_workspace.root), move=True)
    return resource_workspace


def call(workspace, wid=WID, actor='alice'):
    return workspace.call('UnregisterResource', {'resource_id': wid}, actor=actor)
