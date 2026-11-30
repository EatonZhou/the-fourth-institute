"""Shared test fixtures for tool resource."""

import pytest
from management_portal.resources.service import ResourceService
from management_portal.resources.providers import install_resolvers, install_mutation_providers
from management_portal.workbench.integration.resource_index_backend import ResourceIndexService
from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter


FIELDS = {"title": "EDA", "description": "Logic simulation", "usage": "Run /usr/bin/eda"}


@pytest.fixture
def service():
    index = ResourceIndexService(adapters=[ResourceRegistryAdapter()], start_worker=False)
    service = ResourceService(index_provider=index, resolver_loader=install_resolvers,
                              mutation_provider_loader=install_mutation_providers)
    yield service
    index.adapter_layer.stop()
