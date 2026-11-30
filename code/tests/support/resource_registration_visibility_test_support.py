"""Shared test fixtures for resource registration visibility."""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime
from pathlib import Path
import pytest
from knowledge_board_lan import knowledge_backend, knowledge_details, knowledge_source
from management_portal.workbench.integration import resource_index_backend as backend
from management_portal.resources import resource_index_knowledge
from management_portal.resources import ResourceService
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.providers import knowledge
from management_portal.resources.registration import ResourceRegistrationStore


@pytest.fixture
def knowledge_service(tmp_path, monkeypatch):
    project_root = tmp_path / 'Fixture'
    (project_root / 'knowledge_base').mkdir(parents=True)
    monkeypatch.setattr(knowledge_backend, '_parse_projects_yaml', lambda: [
        {'id': 'Fixture', 'path': str(project_root), 'status': 'active'},
    ])
    monkeypatch.setattr(knowledge_source, '_parse_projects_yaml', lambda: [
        {'id': 'Fixture', 'path': str(project_root), 'status': 'active'},
    ])
    monkeypatch.setattr(knowledge_backend, '_get_tag_config', lambda: (
        ['information'], {'information': 'information'},
        {'information': 'information'}, 'visibility-fixture',
    ))
    monkeypatch.setattr(knowledge_source, '_get_tag_config', lambda: (
        ['information'], {'information': 'information'},
        {'information': 'information'}, 'visibility-fixture',
    ))
    configure_runtime(component='resource' if str('0') == '1' else '')
    configure_runtime(signing_key_path=Path(str(tmp_path / 'unused.key')))
    store = backend.IndexStore()
    adapter = resource_index_knowledge.ProjectKnowledgeAdapter()
    store.publish_snapshot(adapter.name, [], {'fixture_generation': 0})
    index = backend.ResourceIndexService(store=store, adapters=[adapter], start_worker=False)
    index.adapter_layer._on_projection_changed = None
    service = ResourceService(
        index_provider=index,
        collaboration_store=CollaborationDescriptorStore(),
        registration_store=ResourceRegistrationStore(),
        resolver_loader=knowledge.install_resolver,
        mutation_provider_loader=knowledge.install_mutation_provider,
    )
    monkeypatch.setattr(knowledge_backend, 'get_resource_service', lambda: service)
    monkeypatch.setattr(knowledge_source, 'get_resource_service', lambda: service)
    monkeypatch.setattr(knowledge_details, 'get_resource_service', lambda: service)
    return service, index


def _register(service, **options):
    options.setdefault('actor', 'test-actor')
    return service.register('information', {
        'project_id': 'Fixture', 'title': 'Registration visibility fixture',
        'body': 'Isolated UTF-8 fixture: 中文。',
    }, **options)
