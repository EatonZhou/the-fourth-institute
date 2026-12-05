"""Persistent Project roots are dependencies, not disposable TAU allocations.

:module: operations.test-workbench
:design: decision_c953eab654cd
"""
from threading import Event, Thread

import pytest

from management_common.resource.identity import get_resource_type_registry
from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope, record_allocation
from management_portal.resources import project_registry
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.service import ResourceService
from management_portal.resources.workspace.store import get_workspace_store


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / 'persistent'; root.mkdir()
    (root / 'marker.txt').write_text('persistent contents')
    with get_registry_store().writer(project_registry.COLLECTION) as writer:
        writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID,
                   {'schema_version': 1, 'projects': [{'id': 'Persistent', 'path': str(root),
                     'directory': {'owner_id': 'Persistent'}}]})
    lifecycle = LifecycleStore()
    scope = lifecycle.open(str(tmp_path / 'case'), actor='owner', run_id='run', case_id='case')
    service = ResourceService.__new__(ResourceService)
    service._identity = get_resource_type_registry()
    return root, lifecycle, scope, service


@pytest.mark.parametrize('owns_project', [False, True])
def test_lazy_root_allocation_follows_project_provenance(sample, owns_project):
    """Real Workspace registration distinguishes an existing Project from this case's Project.

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    root, lifecycle, scope, service = sample
    with lifecycle_scope(scope, actor='owner'):
        if owns_project:
            record_allocation('Persistent')
        wid = service.workspace_id_for_path(root)
        assert service.workspace_id_for_path(root) == wid
        child = root / 'fixture-child'; child.mkdir()
        child_wid = service.workspace_id_for_path(child)
    assert lifecycle.owns(scope, wid) is owns_project
    assert lifecycle.owns(scope, child_wid)
    assert (root / 'marker.txt').read_text() == 'persistent contents'
