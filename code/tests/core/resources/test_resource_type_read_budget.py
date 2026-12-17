"""Resource capability inspection reads fresh deployment state in batches.

:module: resource.service
:design: decision_355ed742bca5
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.resources import ResourceService, isa
from management_portal.resources.resource_types import ResourceTypeError


def test_type_listing_batches_state_reads_and_next_call_sees_changes(
    isolated_portal_case, monkeypatch, record_property,
):
    with isolated_portal_case():
        service = ResourceService(
            resolver_loader=lambda service: None,
            mutation_provider_loader=lambda service: None,
            index_provider=SimpleNamespace(supports_type=lambda kind: False, type_counts=lambda: {}),
        )
        monkeypatch.setattr(isa, '_service', lambda: service)
        store = service.resource_types.store
        rows = Mock(wraps=store.rows)
        monkeypatch.setattr(store, 'rows', rows)
        first = isa.list_resource_types(None)
        assert len(first['types']) == len(service.resource_types.identity.declarations)
        assert rows.call_count == 1
        record_property('list_resource_types_state_reads', rows.call_count)
        record_property('installed_types', sum(row['installed'] for row in first['types']))
        service.resource_types.update('device', False, expected_version=0, actor='fixture')
        rows.reset_mock()
        second = isa.list_resource_types(None)
        assert rows.call_count == 1
        device = next(row for row in second['types'] if row['type'] == 'device')
        assert device['enabled'] is False and device['version'] == 1
        assert next(row for row in first['types'] if row['type'] == 'device')['version'] == 0
        assert second['registry'] == first['registry']


def test_capabilities_validate_current_installation_after_providers_loaded(
    isolated_portal_case, monkeypatch,
):
    with isolated_portal_case():
        service = ResourceService(index_provider=SimpleNamespace(supports_type=lambda kind: False))
        monkeypatch.setattr(service.resource_types.store, 'rows', Mock(side_effect=AssertionError('unused registration state')))
        original_units = service.resource_types.units
        service.resource_types.units = frozenset({'core'})
        assert service.capabilities('device')['resource_type'] == 'device'
        service.resource_types.units = frozenset()
        with pytest.raises(ResourceTypeError) as error:
            service.capabilities('device')
        assert error.value.code == 'resource_type.not_installed'
        service.resource_types.units = original_units


def test_reference_edit_flags_follow_loaded_provider_without_copying_contracts(monkeypatch):
    from management_portal.resources import mutation, project_registry, tool_store
    from management_portal.resources.providers import install_mutation_providers, install_resolvers

    tool = "tool_123456789abc"
    tags = project_registry.KNOWLEDGE_TAGS_ID
    get_tool = Mock(return_value={"resource_id": tool, "title": "Example", "version": 1})
    monkeypatch.setattr(tool_store, "get_tool", get_tool)
    monkeypatch.setattr(project_registry, "knowledge_tags_configuration", lambda: {"version": "1", "tags": []})
    index = SimpleNamespace(supports_type=lambda kind: False, get_resource=Mock(side_effect=KeyError))
    service = ResourceService(index_provider=index, resolver_loader=install_resolvers,
                              mutation_provider_loader=install_mutation_providers)
    copies = Mock(wraps=mutation._copy_contracts)
    monkeypatch.setattr(mutation, "_copy_contracts", copies)
    rows = service.references([tags, tool], actor="alice")["items"]
    assert [row["reference"]["capabilities"] for row in rows] == [
        {"download": True, "edit": True, "save": True},
        {"download": True, "edit": False, "save": False},
    ]
    get_tool.assert_called_once_with(tool)
    copies.assert_not_called()
    assert service.capabilities("knowledge_tags")["content_updatable"]
    assert not service.capabilities("tool")["content_updatable"]


def test_batch_capabilities_keep_validation_and_empty_input(isolated_portal_case):
    with isolated_portal_case():
        service = ResourceService(index_provider=SimpleNamespace(supports_type=lambda kind: False))
        assert service.capabilities_many([]) == {}
        with pytest.raises(ValueError, match='unregistered resource type'):
            service.capabilities_many(['does_not_exist'])
        assert service.capabilities_many(['device', 'device']) == {'device': service.capabilities('device')}


def test_exact_type_and_registration_only_read_selected_states(monkeypatch):
    """资源类型详情和批量登记只读取所选类型的状态。"""
    from management_portal.resources.resource_types import ResourceTypes

    types = ResourceTypes()
    for kind in ("device", "repo", "paper"):
        types.update(kind, True, actor="fixture")
    sizes = []
    rows = types.store.rows

    def observe(*args):
        result = rows(*args)
        sizes.append(set(result))
        return result

    monkeypatch.setattr(types.store, "rows", observe)
    assert types.get("device")["enabled"]
    types.require_many(["device", "repo", "device"], registration=True)
    assert sizes == [{"device"}, {"device", "repo"}]
