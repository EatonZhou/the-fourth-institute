"""Shared test fixtures for project registration ack."""

from __future__ import annotations
from types import SimpleNamespace
from unittest import mock
import pytest
from management_portal.resources import isa as resource_isa
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.providers import project
from management_portal.resources.registration import ResourceRegistrationStore
from tests.support.project_resource_provider_test_support import FakeAccessStore
from tests.support.registry_support import ProjectRegistryYaml, write_projects


ACTOR = 'resident_0123456789ab'


@pytest.fixture
def project_registration(tmp_path, monkeypatch):
    registry = ProjectRegistryYaml()
    write_projects({
        'schema_version': 1,
        'projects': [],
        'status_vocab': ['active'],
    })
    monkeypatch.setattr(project, 'PROJECTS_ROOT', tmp_path / 'Projects')
    access = FakeAccessStore()
    monkeypatch.setattr(project, 'get_portal_access_store', lambda: access)
    index = mock.Mock()
    index.change_targets.return_value = ['project_registry']
    index.queue_change.return_value = ['project_registry']
    index.wait_for_refresh.return_value = True
    service = ResourceService(
        index_provider=index,

        collaboration_store=CollaborationDescriptorStore(),
        registration_store=ResourceRegistrationStore(),
        mutation_provider_loader=project.install_mutation_provider,
    )
    monkeypatch.setattr(resource_isa, '_service', lambda: service)
    from management_portal import society_service
    monkeypatch.setattr(society_service, 'get_society_service', lambda: SimpleNamespace(
        lineage=SimpleNamespace(provision_project_principal=mock.Mock())))
    return service, index, access, registry


def _payload():
    return {'id': 'project-ack-isolated-fixture', 'description': 'Isolated receipt boundary',
            'project_type': 'other'}


def create(arguments=None):
    payload = _payload()
    arguments = arguments or {'project_id': payload['id'], 'description': payload['description'],
                              'project_type': payload['project_type']}
    return resource_isa.create_project(SimpleNamespace(argument=arguments.get, caller=ACTOR))
