"""
:module: resource.service
"""
from __future__ import annotations
from management_portal.society_service import business_fact_views

from tests.support.canonical_domain_fixture import canonical_projection

from pathlib import Path
from unittest import mock

import pytest

from tests.support.registry_support import registry_document

from management_portal.workbench.integration import resource_index_backend
from management_portal.society_service import resource_client
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources import ResourceOperationError, ResourceService
from management_portal.resources.access import ResourceAccessPolicy
from management_portal.resources.collaboration_registry import (
    COLLABORATION_DESCRIPTOR_SCHEMA,
    CollaborationDescriptorStore,
)
from management_portal.resources.schema import normalize_resource_attributes
from tests.support.runtime_configuration_support import BIND_CHILD_DATABASE, child_database_environment



def test_feature_authoritative_record_is_read_before_index_and_authorized(monkeypatch):
    from management_common import feature_contributions
    record = {'resource_id': 'paper_0123456789ab', 'resource_type': 'paper', 'title': 'Current'}
    reader = mock.Mock(return_value=record)
    monkeypatch.setattr(feature_contributions, 'contributions',
                        lambda hook: (('paper', {'paper': reader}),) if hook == 'resource.authoritative_records' else ())
    index = mock.Mock()
    policy = mock.Mock(spec=ResourceAccessPolicy)
    service = ResourceService(index_provider=index, access_policy=policy)
    assert service.get(record['resource_id'], actor='alice') == record
    reader.assert_called_once_with(record['resource_id'])
    policy.authorize_read.assert_called_once_with(record, actor='alice')
    index.get_resource.assert_not_called()
    policy.authorize_read.side_effect = PermissionError('revoked')
    with pytest.raises(PermissionError, match='revoked'):
        service.get(record['resource_id'], actor='alice')
    index.get_resource.assert_not_called()


def test_authoritative_absence_rejects_stale_index_but_uninstalled_feature_does_not_import(monkeypatch):
    from management_common import feature_contributions
    from management_portal.resources import project_registry
    index = mock.Mock()
    record = {'resource_id': 'missing-project', 'resource_type': 'project', 'attributes': {}}
    index.get_resource.return_value = record
    monkeypatch.setattr(feature_contributions, 'contributions',
                        lambda hook: (('projects', {'project': lambda _: None}),) if hook == 'resource.authoritative_records' else ())
    service = ResourceService(index_provider=index)
    with pytest.raises(KeyError):
        service.get('missing-project', actor='alice')
    monkeypatch.setattr(feature_contributions, 'contributions', lambda _: ())
    monkeypatch.setattr(project_registry, 'project', lambda _: pytest.fail('uninstalled feature was read'))
    index.get_resource.return_value = {'resource_id': 'alice', 'resource_type': 'user', 'attributes': {}}
    assert service.get('alice', actor='alice')['resource_type'] == 'user'


def test_resource_index_imports_without_optional_project_formatter(tmp_path, monkeypatch):
    import subprocess
    import sys
    from textwrap import dedent

    import management_portal

    source = Path(management_portal.__file__).parent
    package = tmp_path / 'management_portal'
    package.mkdir()
    for path in source.iterdir():
        if path.name not in {'features', '__pycache__'}:
            (package / path.name).symlink_to(path)
    features = package / 'features'
    features.mkdir()
    (features / 'registry.py').symlink_to(source / 'features' / 'registry.py')

    probe = dedent("""
        import importlib.util
        from management_portal.workbench.integration import resource_index_backend, resource_index_registries

        assert importlib.util.find_spec('management_portal.features.project_resources') is None
        assert resource_index_backend.ResourceIndexService
        adapter = resource_index_registries.ProjectRegistryAdapter()
        assert not adapter.resource_types
        assert adapter.watch_directories() == []
        assert resource_index_registries.CollaborationRegistryAdapter().source_paths() == []
    """)
    monkeypatch.setenv('PYTHONPATH', str(source.parent))
    subprocess.run([sys.executable, '-c', probe], cwd=tmp_path, check=True)


def test_project_index_formatter_requires_one_registered_owner(monkeypatch):
    from management_portal.workbench.integration import resource_index_registries

    formatters = (
        ('projects', {'project': mock.Mock()}),
        ('conflict', {'project': mock.Mock()}),
    )
    monkeypatch.setattr(resource_index_registries, 'contributions', lambda hook: formatters)
    with pytest.raises(ValueError, match='multiple resource index formatters: project'):
        resource_index_registries.ProjectRegistryAdapter()
    for _owner, providers in formatters:
        providers['project'].assert_not_called()


def test_project_direct_record_matches_index_projection(monkeypatch):
    from management_portal.resources import project_registry
    from management_portal.workbench.integration.resource_index_registries import ProjectRegistryAdapter
    from management_portal.features.project_resources import project_resource_index as project
    value = {'id': 'Example', 'path': 'projects:Example', 'description': 'Current project',
             'status': 'active', 'tags': ['tag'], 'project_type': 'academic'}
    monkeypatch.setattr(project_registry, 'project', lambda identity: value if identity == 'Example' else None)
    direct = project.authoritative_record('Example')
    assert direct == ProjectRegistryAdapter().project_record('project', value)
    assert direct['resource_id'] == direct['title'] == 'Example'
    assert direct['attributes']['path'] == value['path']
    assert project.authoritative_record('missing') is None


@pytest.mark.parametrize('mode', ['unregistered', 'uninstalled'])
def test_project_projection_without_feature_neither_imports_nor_reads_domain(mode):
    import subprocess
    import sys

    # Exercise actual projection/scan entry points, not just the core import.
    result = subprocess.run([sys.executable, '-c', BIND_CHILD_DATABASE + "\nimport importlib.abc\nimport sys\nfrom management_portal.features import registry as portal_features\nfrom management_portal.workbench.integration import resource_index_registries\nfrom management_portal.resources import project_registry\n\nmode = sys.argv[1]\nassert 'management_portal.features.project_resources.project_resource_index' not in sys.modules\nif mode == 'unregistered':\n    portal_features.FEATURES = tuple(f for f in portal_features.FEATURES if f.key != 'project_resources')\nportal_features.contributions.cache_clear()\n\nclass NoProjects(importlib.abc.MetaPathFinder):\n    def find_spec(self, name, path=None, target=None):\n        if name == 'management_portal.features.project_resources.project_resource_index':\n            if mode == 'uninstalled':\n                raise ModuleNotFoundError('Project formatter is not installed', name=name)\n            raise AssertionError('Unregistered Projects module was imported')\nsys.meta_path.insert(0, NoProjects())\ndef unexpected_read(*args, **kwargs):\n    raise AssertionError('Projects domain was read without its contribution')\nresource_index_registries.project_provider.load_projects_payload = unexpected_read\nresource_index_registries.project_provider._project_record = unexpected_read\nproject_registry.project = unexpected_read\n\nadapter = resource_index_registries.ProjectRegistryAdapter()\nrecords, state = adapter.scan()\nassert records == []\nassert state['project_count'] == 0 and state['resource_errors'] == []\nchanges = adapter.scan_changes(\n    [adapter.change_key('project', 'Example')],\n    [{'resource_id': 'Example', 'resource_type': 'project'}], {},\n)\nassert changes.upserts == () and changes.deletes == ('Example',)\ntry:\n    adapter.project_record('project', {'id': 'Example'})\nexcept ValueError as exc:\n    assert 'Project index projection is not installed' in str(exc)\nelse:\n    raise AssertionError('Project projection accepted without an owner')\nassert all('project' not in providers for _key, providers in portal_features.contributions('resource.authoritative_records'))\nfrom unittest import mock\nfrom management_portal.resources import ResourceService\nfrom management_portal.resources.access import ResourceAccessPolicy\nindex = mock.Mock()\nindex.get_resource.return_value = {'resource_id': 'Example', 'resource_type': 'project', 'attributes': {}}\naccess = mock.Mock(spec=ResourceAccessPolicy)\nservice = ResourceService(index_provider=index, access_policy=access)\ntry:\n    service.get('Example', actor='alice')\nexcept KeyError:\n    pass\nelse:\n    raise AssertionError('Stale index row was returned without Project authority')\naccess.authorize_read.assert_not_called()\nassert 'management_portal.features.project_resources.project_resource_index' not in sys.modules\n", mode], env=child_database_environment(), capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('sliced', [False, True])
def test_project_resources_survive_presentation_exclusion(monkeypatch, tmp_path, sliced):
    from management_common.distribution import features as distribution_features
    from management_portal.features import registry as portal_features; from management_portal.resources import project_registry; from management_portal.workbench.integration import resource_index_registries

    monkeypatch.setattr(distribution_features, 'included_features', lambda: [])
    assert not distribution_features.included('projects')
    if sliced:
        import shutil
        from management_portal.distribution.engineering import feature_slice
        from management_common.distribution.feature_manifest import installed_features

        source = Path(portal_features.__file__).parent
        target = tmp_path / 'management_portal/features'
        for manifest in source.glob('*/feature.py'):
            (target / manifest.parent.name).mkdir(parents=True)
            shutil.copyfile(manifest, target / manifest.parent.name / manifest.name)
        feature_slice(tmp_path, {'project_resources'})
        shipped = installed_features(target)
        assert [feature.key for feature in shipped] == ['project_resources']
        monkeypatch.setattr(portal_features, 'FEATURES', shipped)
    portal_features.contributions.cache_clear()
    try:
        value = {'id': 'Example', 'description': 'Current', 'path': 'projects:Example'}
        monkeypatch.setattr(project_registry, 'project', lambda identity: value if identity == 'Example' else None)
        monkeypatch.setattr(resource_index_registries.project_provider, 'load_projects_payload',
                            lambda: {'projects': [value]})
        index = mock.Mock()
        index.get_resource.side_effect = AssertionError('Project authority fell back to the index')
        access = mock.Mock(spec=ResourceAccessPolicy)
        service = ResourceService(index_provider=index, access_policy=access)
        record = service.get('Example', actor='alice')
        adapter = resource_index_registries.ProjectRegistryAdapter()
        records, state = adapter.scan()
        assert records == [record] and state['project_ids'] == ['Example']
        assert adapter.project_record('project', value) == record
        access.authorize_read.assert_called_once_with(record, actor='alice')
        index.get_resource.assert_not_called()
    finally:
        portal_features.contributions.cache_clear()


def test_resource_address_trims_boundary_whitespace_after_decoding(subtests, isolated_portal_case):
    """资源地址在解码后去掉首尾空白和斜杠"""
    for address in [
    "%20decision_4a9ba5dfada6%20",
    "%20%2Fdecision_4a9ba5dfada6%2F%20",
    " \tdecision_4a9ba5dfada6\t ",
]:
        with subtests.test(address=address), isolated_portal_case():
            parsed = ResourceService().parse_address(address)
            assert parsed.value == "decision_4a9ba5dfada6"
            assert parsed.root_id == parsed.value


def test_resource_address_rejects_decoded_control_characters(subtests, isolated_portal_case):
    """解码后含 NUL、换行或回车的资源地址被拒绝"""
    for suffix in ["%00", "%0A", "%0D"]:
        with subtests.test(suffix=suffix), isolated_portal_case():
            with pytest.raises(ValueError, match="invalid resource address"):
                ResourceService().parse_address(f"decision_4a9ba5dfada6{suffix}")


@pytest.mark.parametrize("suffix", ["trailing%20", "trailing%E3%80%80", "%20leading", "literal%2520"])
def test_file_address_preserves_encoded_filename_whitespace(suffix, isolated_portal_case):
    from urllib.parse import unquote
    with isolated_portal_case():
        address = "workspace_0123456789ab/file/" + suffix
        parsed = ResourceService().parse_address(address)
        assert parsed.suffix == ("file", unquote(suffix))


def test_resource_read_scope_has_one_normalized_contract_contracts(subtests, isolated_portal_case):
    """read_scope 只接受规范取值，资源 ID 的校验、生成和类型推断统一由身份注册表决定"""
    with subtests.test(contract='test_resource_read_scope_has_one_normalized_contract'), isolated_portal_case() as case_path:
        assert normalize_resource_attributes({'read_scope': 'GLOBAL'})['read_scope'] == 'global'
        with pytest.raises(ValueError, match='invalid resource read_scope'):
            normalize_resource_attributes({'read_scope': 'shared'})
    with subtests.test(contract='test_identity_registry_is_the_only_type_validation_and_generation_rule'), isolated_portal_case() as case_path:
        service = ResourceService()
        generated = service.new_id('dataset')
        parsed = service.validate_id(generated, 'dataset')
        assert parsed.resource_type == 'dataset'
        assert len(parsed.code) == 12
        assert service.validate_id('RobotCompany', 'project').resource_type == 'project'
        assert service.validate_id('alice', 'user').resource_type == 'user'
        with pytest.raises(ValueError, match='does not match type'):
            service.validate_id('dataset_0123456789ab', 'model')
        with pytest.raises(ValueError, match='registered externally'):
            service.new_id('project')
        with pytest.raises(ValueError, match='unregistered resource type'):
            service.new_id('made_up')
    with subtests.test(contract='test_get_supplies_the_canonical_type_to_the_index'), isolated_portal_case():
        resource_id = 'paper_0123456789ab'
        index = mock.Mock()
        index.get_resource.return_value = {'resource_id': resource_id, 'resource_type': 'paper', 'title': 'Paper', 'attributes': {}}
        service = ResourceService(index_provider=index)
        assert service.get(resource_id, actor='test-actor')['resource_id'] == resource_id
        index.get_resource.assert_called_once_with(resource_id, resource_types=('paper',), actor='test-actor')
    with subtests.test(contract='test_get_uses_registered_id_exception_types_without_guessing'), isolated_portal_case():
        index = mock.Mock()
        index.get_resource.return_value = {'resource_id': 'alice', 'resource_type': 'user', 'title': 'Alice', 'attributes': {}}
        service = ResourceService(index_provider=index)
        assert service.get('alice', actor='test-actor')['resource_type'] == 'user'
        index.get_resource.assert_called_once_with('alice', resource_types=mock.ANY, actor='test-actor')
        assert sorted(index.get_resource.call_args.kwargs['resource_types']) == ['project', 'user']
        # Project existence belongs to its registry, not a stale index row.
        index.get_resource.return_value = {'resource_id': 'missing-project', 'resource_type': 'project', 'attributes': {}}
        with pytest.raises(KeyError):
            service.get('missing-project', actor='test-actor')
    with subtests.test(contract='test_formal_derived_resident_reference_uses_lineage_url'), isolated_portal_case():
        index = mock.Mock()
        index.get_resource.return_value = {'resource_id': 'resident_fedcba987654', 'resource_type': 'resident', 'title': 'Derived resident', 'summary': '', 'facets': ['resident', 'collaboration'], 'attributes': {'relations': [{'kind': 'root', 'target_id': 'resident_0123456789ab'}]}}
        policy = mock.Mock(spec=ResourceAccessPolicy)
        service = ResourceService(index_provider=index, access_policy=policy)
        service.register_resolver('resident', lambda address, **_context: {'address': address, 'root_id': address, 'resource_type': 'resident', 'target_kind': 'resident', 'record': {'resource_id': address}, 'portal_url': '/lineage?resident=resident_fedcba987654', 'exists': True})
        resolved = service.resolve('resident_fedcba987654', actor='CASE-A')
        reference = service.reference('resident_fedcba987654', actor='CASE-A')
        assert resolved['portal_url'] == '/lineage?resident=resident_fedcba987654'
        assert reference['url'] == '/lineage?resident=resident_fedcba987654'
    with subtests.test(contract='test_resolution_contract_and_access_policy_are_applied_at_the_facade'), isolated_portal_case():
        policy = mock.Mock(spec=ResourceAccessPolicy)
        service = ResourceService(access_policy=policy)
        service.register_resolver('device', lambda address, **_context: {'root_id': address, 'resource_type': 'device', 'target_kind': 'device', 'record': {'resource_id': address, 'name': 'Build host'}})
        resolved = service.resolve('device_0123456789ab', actor='alice')
        assert resolved['schema'] == 'tfi.resource_resolution'
        assert resolved['address'] == 'device_0123456789ab'
        assert resolved['resource_id'] == 'device_0123456789ab'
        assert resolved['record']['name'] == 'Build host'
        policy.authorize_read.assert_called_once_with(resolved, actor='alice')


def test_resident_resource_bundle_uses_one_resource_service_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同步 Resident 资源包只发一次 ResourceService 请求，并带上 Workspace 关系"""
    calls: list[list[dict]] = []

    class Service:
        @staticmethod
        def sync_collaboration_resources(resources):
            payload = [dict(item) for item in resources]
            calls.append(payload)
            return {
                "resources": [
                    {"resource_id": item["descriptor"]["resource_id"]}
                    for item in payload
                ],
            }

    monkeypatch.setattr(resource_client, "get_resource_service", lambda: Service())
    resident_id = "resident_0123456789ab"
    workspace_id = "workspace_abcdefabcdef"
    result = resource_client.sync_resident_resource_bundles(
        [{
            "resident_id": resident_id,
            "lineage_id": "lineage_222222222222",
            "title": "Resident",
            "project_id": "RobotCompany",
            "backend": "codex",
            "workspace_bindings": [{
                "workspace_id": workspace_id,
                "path": str(tmp_path / "workspace"),
            }],
        }],
        updated_by="CASE-A",
    )

    assert len(calls) == 1
    assert [
        item["descriptor"]["resource_id"]
        for item in calls[0]
    ] == [resident_id]
    assert {"kind": "workspace", "target_id": workspace_id} in calls[0][0]["descriptor"]["relations"]
    assert result == 1


def test_resident_bundle_sync_preserves_shared_workspace_references(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """共享 Workspace 的多个 Resident 各自保留该关系，不另写 Workspace 描述符"""
    synchronized: list[dict] = []

    class Service:
        @staticmethod
        def sync_collaboration_resources(resources):
            synchronized.extend(dict(item) for item in resources)
            return {
                "resources": [
                    {"resource_id": item["descriptor"]["resource_id"]}
                    for item in resources
                ]
            }

    monkeypatch.setattr(resource_client, "get_resource_service", lambda: Service())
    workspace_id = "workspace_abcdefabcdef"
    workspace_path = str(tmp_path / "shared")
    records = [
        {
            "resident_id": "resident_111111111111",
            "lineage_id": "lineage_111111111111",
            "workspace_bindings": [{"workspace_id": workspace_id, "path": workspace_path}],
        },
        {
            "resident_id": "resident_222222222222",
            "lineage_id": "lineage_111111111111",
            "workspace_bindings": [{"workspace_id": workspace_id, "path": workspace_path}],
        },
    ]

    assert resource_client.sync_resident_resource_bundles(records) == 2
    workspaces = [
        item for item in synchronized
        if item["descriptor"]["resource_id"] == workspace_id
    ]
    assert workspaces == []
    assert [item["descriptor"]["resource_id"] for item in synchronized] == [
        "resident_111111111111",
        "resident_222222222222",
    ]
    assert all({"kind": "workspace", "target_id": workspace_id} in
               item["descriptor"]["relations"] for item in synchronized)


def test_directory_domain_views_preserve_supplied_facts_without_resource_rpc(monkeypatch):
    """目录领域视图原样保留传入的记录字段，不附加权限字段，不调用资源 RPC"""
    monkeypatch.setattr(resource_client, "get_resource_service", lambda: pytest.fail("domain view used resource RPC"))
    records = [{"lineage_id": "lineage_111111111111", "title": "Live", "project_id": "RobotCompany"},
               {"lineage_id": "lineage_222222222222", "title": "Other"}]
    hydrated = business_fact_views.canonical_views(records, id_field="lineage_id", actor="sample_admin")
    assert hydrated == records and hydrated[0] is not records[0]


def test_collaboration_sync_projects_the_committed_descriptor_contracts(monkeypatch, tmp_path, subtests, isolated_portal_case):
    """协作描述提交后直接投影这一对象，内容未变时不重写领域记录。"""
    with subtests.test(contract='test_collaboration_sync_notifies_the_exact_descriptor_path'), isolated_portal_case():
        with monkeypatch.context() as monkeypatch:
            item = canonical_projection("resident_0123456789ab", title="Resident")
            descriptor = item["descriptor"]
            collaboration = CollaborationDescriptorStore()
            index = mock.Mock()
            service = ResourceService(collaboration_store=collaboration, index_provider=index)
            service.sync_collaboration_resource(descriptor)
            index.project_updated.assert_called_once_with('resident', {'resource_id': descriptor['resource_id']})
    with subtests.test(contract='test_collaboration_store_skips_semantically_unchanged_write'), isolated_portal_case():
        with monkeypatch.context() as monkeypatch:
            store = CollaborationDescriptorStore()
            descriptor = {'schema': COLLABORATION_DESCRIPTOR_SCHEMA, 'resource_id': 'resident_0123456789ab', 'title': 'Resident', 'summary': '', 'project_ids': [], 'relations': [], 'attributes': {}, 'created_at': '', 'updated_at': ''}
            first, first_changed = store.put_with_change(descriptor)
            monkeypatch.setattr('management_portal.resources.registry_store.RegistryWriter.put', lambda *_args: (_ for _ in ()).throw(AssertionError('unchanged descriptor must not be rewritten')))
            second, second_changed = store.put_with_change(descriptor)
            assert first_changed is True
            assert second_changed is False
            assert second == first


def test_unchanged_collaboration_sync_repairs_projection_contracts(monkeypatch, subtests, isolated_portal_case):
    """重试同一协作描述会补齐此前提交后可能失败的索引投影。"""
    with subtests.test(contract='test_unchanged_collaboration_sync_does_not_notify'), isolated_portal_case():
        with monkeypatch.context() as monkeypatch:
            item = canonical_projection("resident_0123456789ab", title="Resident")
            descriptor = item["descriptor"]
            collaboration = CollaborationDescriptorStore()
            index = mock.Mock()
            service = ResourceService(collaboration_store=collaboration, index_provider=index)
            service.sync_collaboration_resource(**item)
            index.reset_mock()
            service.sync_collaboration_resource(descriptor)
            index.project_updated.assert_called_once_with('resident', {'resource_id': descriptor['resource_id']})

def test_collaboration_bundle_validates_before_writing_and_notifies_after_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """协作资源包先整体校验再写入、提交后才通知，含 Workspace 或非法 ID 时整包不写"""
    collaboration = CollaborationDescriptorStore()
    service = ResourceService(
        collaboration_store=collaboration,

    )
    resident_id = "resident_0123456789ab"
    lineage_id = "lineage_987654321abc"
    workspace_id = "workspace_abcdefabcdef"
    resources = [
        {
            "descriptor": {
                "schema": COLLABORATION_DESCRIPTOR_SCHEMA,
                "resource_id": resident_id,
                "title": "Resident",
                "summary": "",
                "project_ids": [],
                "relations": [],
                "attributes": {},
                "created_at": "",
                "updated_at": "",
            },

        },
        {
            "descriptor": {
                "schema": COLLABORATION_DESCRIPTOR_SCHEMA,
                "resource_id": workspace_id,
                "title": "Workspace",
                "summary": "",
                "project_ids": [],
                "relations": [{"kind": "resident", "target_id": resident_id}],
                "attributes": {"path": str(tmp_path / "workspace")},
                "created_at": "",
                "updated_at": "",
            },

        },
    ]
    resources[0] = canonical_projection(resident_id, title="Resident", lineage_id=lineage_id)
    # Workspace projections are refused (WorkspaceStore owns them); a Lineage is the second live item.
    workspace_item = resources[1]
    resources[1] = canonical_projection(lineage_id, title="Lineage")
    notifications: list[str] = []

    def notify(resource_type, record) -> None:
        assert registry_document("resident", resident_id) is not None
        assert registry_document("lineage", lineage_id) is not None
        notifications.append(str(record["resource_id"]))

    index = mock.Mock()
    index.project_updated.side_effect = notify
    monkeypatch.setattr(service, "_index_provider", index)

    result = service.sync_collaboration_resources(resources)

    assert [item["resource_id"] for item in result["resources"]] == [
        resident_id,
        lineage_id,
    ]
    assert notifications == [resident_id, lineage_id]

    other_resident_id = "resident_abcdef012345"
    with pytest.raises(ValueError, match="Workspace mutations belong to the Workspace store"):
        service.sync_collaboration_resources([
            canonical_projection(other_resident_id, title="Other", lineage_id=lineage_id),
            workspace_item,
        ])
    assert registry_document("resident", other_resident_id) is None
    assert notifications == [resident_id, lineage_id]

    invalid_bundle_root = tmp_path / "invalid-bundle"
    invalid_bundle = [
        resources[0],
        {
            **resources[1],
            "descriptor": {**resources[1]["descriptor"], "resource_id": "lineage_invalid"},
        },
    ]
    fresh = ResourceService(
        collaboration_store=CollaborationDescriptorStore(),

    )
    with pytest.raises(ValueError):
        fresh.sync_collaboration_resources(invalid_bundle)
    assert not list(invalid_bundle_root.glob("*.yaml"))
    assert not (
        tmp_path / "invalid-bundle-collaboration" / "residents"
    ).exists()


def test_collaboration_store_cold_exact_write_does_not_parse_the_type(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新打开的协作描述符存储写入单条记录时不读取已有快照或变更"""
    writer = CollaborationDescriptorStore()
    template = {
        "schema": COLLABORATION_DESCRIPTOR_SCHEMA,
        "title": "Resident",
        "summary": "",
        "project_ids": [],
        "relations": [],
        "attributes": {},
        "created_at": "",
        "updated_at": "",
    }
    for index in range(32):
        writer.put({
            **template,
            "resource_id": f"resident_{index:012x}",
        })
    cold = CollaborationDescriptorStore()
    reads: list[str] = []
    for method in ("snapshot", "changes_since", "get_many"):
        monkeypatch.setattr(cold._registry, method, lambda *args, _method=method: reads.append(_method))
    cold.put({
        **template,
        "resource_id": "resident_ffffffffffff",
    })

    assert reads == []


def test_address_resolution_is_registered_by_type() -> None:
    """地址解析器按资源类型注册，重复注册或未登记的类型被拒绝"""
    service = ResourceService()
    resolved_calls: list[tuple[str, str]] = []

    def resolve(address: str, **context):
        resolved_calls.append((address, str(context.get("actor") or "")))
        return {
            "address": address,
            "root_id": address.partition("/")[0],
            "resource_type": "device",
            "target_kind": "device",
            "record": {"resource_id": address},
            "exists": True,
        }

    service.register_resolver("device", resolve)
    parsed = service.parse_address("/device_0123456789ab/")
    result = service.resolve("device_0123456789ab", actor="alice")

    assert parsed.root_id == "device_0123456789ab"
    assert parsed.resource_type == "device"
    assert result["target_kind"] == "device"
    assert resolved_calls == [("device_0123456789ab", "alice")]
    with pytest.raises(ValueError, match="already registered"):
        service.register_resolver("device", resolve)
    with pytest.raises(ValueError, match="unregistered resource type"):
        service.register_resolver("unknown", resolve)


def test_exact_address_query_uses_actor_aware_resolver_before_fuzzy_index(tmp_path) -> None:
    """查询词是精确资源地址时按调用者身份解析，不走模糊索引查询"""
    index = mock.Mock()
    index.get_resource.return_value = {
        "resource_id": "repo_0123456789ab",
        "resource_type": "repo",
        "title": "Portal repo",
        "summary": "Canonical checkout",
        "facets": ["repo"],
        "attributes": {"project_ids": ["TFI Portal"], "status": "active"},
        "url": "/resource/repo?id=repo_0123456789ab",
    }
    service = ResourceService(index_provider=index)
    calls: list[tuple[str, str]] = []
    (tmp_path / "README.md").write_text("report", encoding="utf-8")

    def resolve(address: str, **context):
        calls.append((address, str(context.get("actor") or "")))
        return {
            "address": address,
            "root_id": "repo_0123456789ab",
            "resource_type": "repo",
            "target_kind": "repo",
            "checkout_path": str(tmp_path),
            "record": {"resource_id": "repo_0123456789ab"},
            "exists": True,
        }

    from management_portal.resources.providers import folder_files
    folder_files.register(service, "repo", resolve, root=lambda resolved: tmp_path)
    payload = service.query(
        q="repo_0123456789ab/file/README.md",
        actor="sample_admin",
        resource_types=["repo"],
        projects=["TFI Portal"],
        statuses=["active"],
        limit=10,
    )

    assert calls == [("repo_0123456789ab", "sample_admin")]
    assert payload["total"] == 1
    assert payload["resources"][0]["address"] == "repo_0123456789ab/file/README.md"
    assert payload["resources"][0]["title"] == "README.md"
    assert (
        payload["resources"][0]["url"]
        == "/api/resources/content?address=repo_0123456789ab%2Ffile%2FREADME.md"
    )
    index.query.assert_not_called()


def test_reference_projects_preview_metadata(isolated_portal_case):
    """资源引用带上解析结果中的内容类型、媒体类型和大小"""
    with isolated_portal_case():
        index = mock.Mock()
        index.get_resource.return_value = {
            'resource_id': 'lineage_0123456789ab',
            'resource_type': 'lineage',
            'title': 'Root Lineage',
            'attributes': {},
        }
        service = ResourceService(index_provider=index)
        address = 'lineage_0123456789ab/program/component/event_source_111111111111'
        service.register_resolver('lineage', lambda requested, **_context: {
            'address': requested,
            'root_id': 'lineage_0123456789ab',
            'resource_type': 'lineage',
            'target_kind': 'lineage_program_component',
            'record': {'resource_id': 'lineage_0123456789ab'},
            'filename': 'event-report.md',
            'content_kind': 'markdown',
            'content_size': 42,
            'exists': True,
        })

        reference = service.reference(address, actor='alice')

        assert reference['content_kind'] == 'markdown'
        assert reference['media_type'] == 'text/markdown'
        assert reference['content_size'] == 42


def test_nested_reference_presents_the_resolved_child_not_its_indexed_root_contracts(tmp_path, subtests, isolated_portal_case):
    """嵌套地址的引用展示解析出的子对象标题和链接，动作不看项目角色"""
    with subtests.test(contract='test_nested_reference_presents_the_resolved_child_not_its_indexed_root'), isolated_portal_case() as case_path:
        tmp_path = case_path
        index = mock.Mock()
        index.get_resource.return_value = {'resource_id': 'lineage_0123456789ab', 'resource_type': 'lineage', 'title': 'Root Lineage', 'summary': 'Root summary', 'facets': ['lineage'], 'attributes': {'status': 'active'}}
        service = ResourceService(index_provider=index)
        address = 'lineage_0123456789ab/program/component/event_source_111111111111'
        service.register_resolver('lineage', lambda requested, **_context: {'address': requested, 'root_id': 'lineage_0123456789ab', 'resource_type': 'lineage', 'target_kind': 'lineage_program_component', 'record': {'resource_id': 'lineage_0123456789ab'}, 'title': 'B 完成一轮', 'summary': 'Event Source · resident.work_finished', 'portal_url': '/lineage?lineage=lineage_0123456789ab&program_item=event_source_111111111111', 'exists': True})
        reference = service.reference(address, actor='alice')
        assert reference['resource_id'] == 'lineage_0123456789ab'
        assert reference['title'] == 'B 完成一轮'
        assert reference['summary'] == 'Event Source · resident.work_finished'
        assert reference['url'].endswith('&program_item=event_source_111111111111')
        assert reference['facets'] == ['lineage']


def test_resolution_rejects_every_identity_alias_in_a_resource_record_contracts(subtests, isolated_portal_case):
    """解析结果记录中带 device_id 等身份别名时拒绝，未注册解析器的类型直接报错"""
    with subtests.test(contract='test_resolution_rejects_every_identity_alias_in_a_resource_record'), isolated_portal_case() as case_path:
        service = ResourceService()
        service.register_resolver('device', lambda address, **_context: {'root_id': address, 'resource_type': 'device', 'record': {'resource_id': address, 'device_id': address}})
        with pytest.raises(ValueError, match='identity aliases: device_id'):
            service.resolve('device_0123456789ab')
    with subtests.test(contract='test_registered_type_without_a_resolver_is_rejected'), isolated_portal_case() as case_path:
        index = mock.Mock()
        service = ResourceService(index_provider=index)
        with pytest.raises(ValueError, match='no address resolver registered for device'):
            service.resolve('device_0123456789ab', actor='alice')
    with subtests.test(contract='test_change_notification_routes_by_resource_or_source_not_adapter_name'), isolated_portal_case():
        adapter = _TypedAdapter()
        index = resource_index_backend.ResourceIndexService(store=resource_index_backend.IndexStore(), adapters=[adapter], start_worker=False)
        service = ResourceService(index_provider=index)
        created = service.notify_source_changed(resource_id='paper_0123456789ab', kind='created')
        coalesced = service.notify_source_changed(path='/tmp/example.paper', kind='updated')
        assert created['accepted'] is True
        assert created['targets'] == ['paper']
        assert created['queued'] == ['paper']
        assert coalesced['accepted'] is True
        assert coalesced['targets'] == ['paper']
        assert coalesced['queued'] == []
        assert index.adapter_layer._pending['paper'].full is True
        with pytest.raises(ValueError, match='does not match type'):
            service.notify_source_changed(resource_id='paper_0123456789ab', resource_type='search')
    with subtests.test(contract='test_portal_device_credential_operation_targets_effective_resource'), isolated_portal_case():
        device_id = 'device_0123456789ab'
        parent_id = 'device_abcdef012345'
        service = ResourceService()
        with mock.patch('management_portal.permission_system.allows', return_value=True), mock.patch('management_portal.resources.device_identity_backend.effective_ssh_access', return_value={'host': 'gpu-parent', 'via_resource_id': parent_id, 'credential_saved': False}), mock.patch('management_portal.resources.device_identity_backend.save_device_ssh_password', return_value={'resource_id': parent_id, 'credential_saved': True}) as save_credential:
            result = service.update_device_ssh_credential(device_id, 'secret', actor='alice')
        assert result == {'resource_id': device_id, 'via_resource_id': parent_id, 'credential_saved': True}
        save_credential.assert_called_once_with(parent_id, 'secret')
    with subtests.test(contract='test_registration_projects_without_refresh_wait'), isolated_portal_case():
        repo_id = 'repo_0123456789ab'
        index = mock.Mock()
        index.change_targets.return_value = ['resource_registry']
        index.queue_change.return_value = ['resource_registry']
        index.wait_for_refresh.return_value = True
        service = ResourceService(index_provider=index)
        service.register_mutation_provider('repo', register=lambda _payload, **_context: {'resource_id': repo_id}, unregister=lambda resource_id, **_context: {'resource_id': resource_id, 'deleted': True}, register_contract={'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False})
        result = service.register('repo', {'path': '/tmp/sample'}, actor='test-actor', wait_for_index=True, index_timeout=7)
        assert result == {'resource_id': repo_id}
        index.project_registered.assert_called_once_with('repo', result)
        index.wait_for_refresh.assert_not_called()
    with subtests.test(contract='test_committed_registration_reports_projection_failure'), isolated_portal_case():
        repo_id = 'repo_0123456789ab'
        index = mock.Mock()
        index.project_registered.side_effect = RuntimeError('index unavailable')
        service = ResourceService(index_provider=index)
        service.register_mutation_provider('repo', register=lambda _payload, **_context: {'resource_id': repo_id}, unregister=lambda resource_id, **_context: {'resource_id': resource_id, 'deleted': True}, register_contract={'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False})
        with pytest.raises(ResourceOperationError) as raised:
            service.register('repo', {'path': '/tmp/sample'}, actor='test-actor')
        assert raised.value.details['domain_committed'] is True
        assert raised.value.details['stage'] == 'index_projection'


def test_failed_resolver_loader_rolls_back_before_retry() -> None:
    """解析器加载失败时回滚已注册部分，下次请求重新加载成功"""
    attempts = 0

    def load(service: ResourceService) -> None:
        nonlocal attempts
        attempts += 1
        service.register_resolver(
            "device",
            lambda address, **_context: {
                "root_id": address,
                "resource_type": "device",
                "record": {"resource_id": address},
            },
        )
        if attempts == 1:
            raise RuntimeError("resolver loader failed")

    service = ResourceService(resolver_loader=load)
    with pytest.raises(RuntimeError, match="resolver loader failed"):
        service.resolve("device_0123456789ab", actor="test-actor")

    assert service.resolve("device_0123456789ab", actor="test-actor")["resource_id"] == (
        "device_0123456789ab"
    )
    assert attempts == 2


def test_indexed_resolver_loader_retries_after_temporary_index_failure() -> None:
    """索引暂时故障导致解析器加载失败后，下次请求重试成功"""
    class FlakyIndex:
        def __init__(self) -> None:
            self.calls = 0

        def indexed_types(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("temporary index failure")
            return frozenset({"device"})

        @staticmethod
        def supports_type(resource_type: str) -> bool:
            return resource_type == "device"

    index = FlakyIndex()

    def load(service: ResourceService) -> None:
        service.register_index_backed_resolver(
                lambda address, **_context: {
                    "root_id": address,
                    "resource_type": "device",
                    "record": {"resource_id": address},
                }
            )

    service = ResourceService(index_provider=index, resolver_loader=load)

    with pytest.raises(RuntimeError, match="temporary index failure"):
        service.capabilities("device")

    capabilities = service.capabilities("device")
    assert capabilities["resolvable"] is True
    assert index.calls == 2


class _TypedAdapter:
    name = "paper"
    resource_types = frozenset({"paper"})

    def fingerprint(self) -> str:
        return "one"

    def scan(self):
        return [], {}

    def owns_path(self, path: Path) -> bool:
        return path.suffix == ".paper"


def test_a_resident_registers_a_project_resource_without_a_project_role() -> None:
    """Resident 无需 Project 角色即可登记 Project 资源

    ResourceService.register 不检查 Project 角色：Resident 登记带 project_id 的实验资源时直接成功。
    """
    experiment_id = "experiment_0123456789ab"
    index = mock.Mock()
    service = ResourceService(index_provider=index)
    service.register_mutation_provider(
        "experiment",
        register=lambda payload, **_context: {
            "resource_id": experiment_id,
            **payload,
        },
        register_contract={'type': 'object', 'properties': {
            'project_id': {'type': 'string'}, 'title': {'type': 'string'}},
            'required': ['project_id', 'title'], 'additionalProperties': False},
    )

    created = service.register(
        "experiment",
        {"project_id": "ACLink", "title": "Sparse model experiment"},
        actor="resident_111111111111",
    )

    assert created["resource_id"] == experiment_id
    assert created["project_id"] == "ACLink"
    index.project_registered.assert_called_once_with("experiment", created)


def test_open_content_resolves_once_before_reading_or_streaming(tmp_path) -> None:
    """打开资源内容时只解析一次再读取或流式返回，匿名调用被拒绝"""
    service = ResourceService(index_provider=mock.Mock())
    address = "information_0123456789ab"
    file_address = "skill_0123456789ab/file/report.pdf"
    file_path = tmp_path / "report.pdf"
    file_path.write_bytes(b"pdf")
    counts = {"information": 0, "file": 0, "read": 0}

    def information_resolve(value, **_context):
        counts["information"] += 1
        return {"address": value, "root_id": value, "resource_type": "information", "target_kind": "knowledge", "record": {"resource_id": value}, "exists": True}

    def information_read(resolved, **_context):
        counts["read"] += 1
        return b"body", "text/plain", resolved

    def file_resolve(value, **_context):
        counts["file"] += 1
        return {"address": value, "root_id": "skill_0123456789ab", "resource_type": "skill", "target_kind": "file", "record": {"resource_id": "skill_0123456789ab"}, "resolved_path": str(file_path), "exists": True}

    def read_range(resolved, *, start, end, actor, **_context):
        assert actor == "alice"
        with open(resolved["resolved_path"], "rb") as stream:
            stream.seek(start)
            return stream.read(end - start + 1), "application/pdf", resolved

    service.register_resolver("information", information_resolve, read_content=information_read, replace=True)
    service.register_resolver("skill", file_resolve, read_content_range=read_range, replace=True)

    data, content_type, resolution = service.open_content(address, actor="alice")
    assert (data, content_type, resolution["address"]) == (b"body", "text/plain", address)
    plan = service.open_content(file_address, actor="alice")
    assert (plan["target_kind"], plan["address"], plan["resolved_path"]) == ("file", file_address, "")
    assert counts == {"information": 1, "file": 1, "read": 1}
    data, mime, _ = service.read_content_range(plan["address"], start=1, end=2, actor="alice")
    assert (data, mime, counts["file"]) == (b"df", "application/pdf", 2)
    with pytest.raises(PermissionError):
        service.read_content_range(plan["address"], start=1, end=2, actor="")
    with pytest.raises(PermissionError):
        service.open_content(address, actor="")
    assert counts["read"] == 1


def test_every_signed_in_user_may_reference_and_update_resource_content() -> None:
    """任何登录用户都可以引用并修改资源正文

    引用与修改共用同一条规则：viewer 与 editor 都得到可下载、可编辑、可保存的引用，并都能修改正文。
    """
    resource_id = "information_0123456789ab"
    index = mock.Mock()
    index.get_resource.return_value = {
        "resource_id": resource_id,
        "resource_type": "information",
        "title": "Editable information",
        "facets": ["knowledge"],
        "attributes": {"project_ids": ["AI员工"]},
    }
    service = ResourceService(index_provider=index)
    service.register_resolver(
        "information",
        lambda _address, **_context: {
            "address": resource_id,
            "root_id": resource_id,
            "resource_type": "information",
            "target_kind": "knowledge",
            "record": {
                "resource_id": resource_id,
                "title": "Editable information",
                "filename": "editable-information.md",
                "version": {"number": 4},
            },
            "filename": "editable-information.md",
            "exists": True,
        },
        read_content=lambda *_args, **_kwargs: (
            b"# Editable information\n",
            "text/markdown",
            {},
        ),
    )
    service.register_mutation_provider(
        "information",
        update=lambda current_id, payload, **_context: {
            "resource_id": current_id,
            "text": payload["text"],
            "project_ids": ["AI员工"],
        },
        content_updatable=True,
        update_contract={'type': 'object', 'properties': {'text': {'type': 'string'}},
                         'required': ['text'], 'additionalProperties': False},
    )

    viewer_reference = service.reference(resource_id, actor="viewer")
    assert viewer_reference["capabilities"]["edit"] is True
    assert service.update(resource_id, {"text": "viewer edit"}, actor="viewer")["text"] == "viewer edit"

    editor_reference = service.reference(resource_id, actor="editor")
    assert editor_reference["filename"] == "editable-information.md"
    assert editor_reference["version"] == "4"
    assert editor_reference["capabilities"] == {
        "download": True,
        "edit": True,
        "save": True,
    }
    updated = service.update(resource_id, {"text": "editor edit"}, actor="editor")
    assert updated["text"] == "editor edit"


def test_resource_mutations_dispatch_by_type_and_notify_the_derived_index(tmp_path) -> None:
    """资源登记、更新、注销按类型分发并通知索引，权限同步失败时报告已提交"""
    repo_id = "repo_0123456789ab"
    calls: list[tuple[str, object, str]] = []
    index = mock.Mock()
    index.change_targets.return_value = ["resource_registry"]
    index.queue_change.return_value = ["resource_registry"]
    service = ResourceService(index_provider=index)

    def register(payload, **context):
        calls.append(
            (
                "register",
                payload,
                context["actor"],
            )
        )
        return {"resource_id": repo_id, "name": "sample"}

    def unregister(resource_id, **context):
        calls.append(
            (
                "unregister",
                resource_id,
                context["actor"],
            )
        )
        return {"resource_id": resource_id, "deleted": True}

    def update(resource_id, payload, **context):
        calls.append(
            (
                "update",
                (resource_id, payload),
                context["actor"],
            )
        )
        return {"resource_id": resource_id, "name": "updated"}

    service.register_mutation_provider(
        "repo",
        register=register,
        unregister=unregister,
        update=update,
        register_contract={'type': 'object', 'properties': {'path': {'type': 'string'}},
                           'required': ['path'], 'additionalProperties': False},
        update_contract={'type': 'object', 'properties': {'operation': {'const': 'set_remote'}},
                         'required': ['operation'], 'additionalProperties': False},
    )
    created = service.register(
        "repo",
        {"path": "/tmp/sample"},
        actor="alice",
    )
    deleted = service.unregister(
        repo_id,
        actor="alice",
    )
    updated = service.update(
        repo_id,
        {"operation": "set_remote"},
        actor="alice",
    )

    assert created == {"resource_id": repo_id, "name": "sample"}
    assert deleted == {"resource_id": repo_id, "deleted": True}
    assert updated == {"resource_id": repo_id, "name": "updated"}
    assert calls == [
        (
            "register",
            {"path": "/tmp/sample"},
            "alice",
        ),
        ("unregister", repo_id, "alice"),
        (
            "update",
            (repo_id, {"operation": "set_remote"}),
            "alice",
        ),
    ]
    index.project_registered.assert_called_once_with("repo", created)
    index.project_unregistered.assert_called_once_with("repo", repo_id)
    index.project_updated.assert_called_once()
    assert index.project_updated.call_args.args[0] == 'repo'
    assert index.project_updated.call_args.args[1]['resource_id'] == repo_id
    index.change_targets.assert_not_called()
    index.queue_change.assert_not_called()
    with pytest.raises(
        ValueError,
        match="no mutation provider registered for article",
    ):
        service.register("article", {"path": "/tmp/article"})

    from management_portal.hatg.contracts import normalize_error
    from management_portal.resources.errors import (
        ResourceOperationError, resource_error_from_payload, resource_error_payload,
    )

    for operation, kind in (("register", "create"), ("update", "update"), ("unregister", "delete")):
        committed = tmp_path / operation

        def mutate(*_args, **_kwargs):
            committed.write_text(operation, encoding="utf-8")
            return {"resource_id": repo_id}

        from management_portal import permission_system

        failing = mock.Mock(side_effect=ValueError("missing_canonical_parent"))
        target = ResourceService(index_provider=index)
        target.register_mutation_provider(
            "repo", register=mutate, update=mutate, unregister=mutate,
            register_contract={'type': 'object', 'additionalProperties': False},
            update_contract={'type': 'object', 'additionalProperties': False},
        )
        args = ("repo", {}) if operation == "register" else (repo_id, {}) if operation == "update" else (repo_id,)
        index.reset_mock()
        hook = "unregister_resources" if operation == "unregister" else "sync_resource"
        with mock.patch.object(permission_system, hook, failing), pytest.raises(ResourceOperationError) as raised:
            getattr(target, operation)(*args, actor="alice")
        assert committed.read_text(encoding="utf-8") == operation
        failing.assert_called_once()
        index.queue_change.assert_not_called()
        for error in (raised.value, resource_error_from_payload(resource_error_payload(raised.value))):
            failure = normalize_error(error).to_dict()
            assert failure["code"] == "instruction.failed"
            assert failure["commit_state"] == "committed"
            assert failure["retryable"] is False
            assert failure["details"]["resource_id"] == repo_id
            assert failure["details"]["mutation"] == kind
            assert failure["details"]["stage"] == "authorization_sync"
            assert failure["details"]["cause"]["message"] == "missing_canonical_parent"

    target = ResourceService(index_provider=index)
    target.register_mutation_provider(
        "repo", register=mock.Mock(side_effect=ValueError("invalid input")),
        register_contract={'type': 'object', 'additionalProperties': False},
    )
    with pytest.raises(ValueError) as raised:
        target.register("repo", {}, actor="alice")
    failure = normalize_error(raised.value).to_dict()
    assert failure["commit_state"] == "not_committed"
    assert failure["code"] == "instruction.invalid_arguments"


def test_resource_service_has_no_generic_action_entry() -> None:
    """ResourceService 没有通用动作入口和动作提供器，专用操作是具名指令方法"""
    service = ResourceService()

    assert not hasattr(service, "action")
    assert not hasattr(service, "register_action_provider")
    for operation in ("check_device_ssh", "update_device_ssh_credential", "delete_device_ssh_credential",
                      "run_device_command", "update_knowledge_file_name", "move_knowledge_items"):
        assert callable(getattr(service, operation))


def test_warm_waits_for_index_readiness(tmp_path, monkeypatch) -> None:
    """ResourceService 预热时索引尚未就绪则重试直到可查询"""
    # The server warm-up queries the index once, waiting for an index that is
    # still starting.
    from management_portal.resources import service_index as service_module
    from management_portal.resources.errors import ResourceServiceUnavailable

    index = mock.Mock()
    index.query.side_effect = [ResourceServiceUnavailable("resource projection unavailable: paper"), {"resources": []}]
    service = ResourceService.__new__(ResourceService)
    service._index = lambda: index
    monkeypatch.setattr(service_module.time, "sleep", lambda _seconds: None)

    service.warm()

    assert index.query.call_args_list == [mock.call(actor="", limit=1)] * 2


def test_warm_without_an_index_stops_quietly(tmp_path, monkeypatch) -> None:
    """没有索引时 ResourceService 预热直接结束不报错"""
    service = ResourceService.__new__(ResourceService)
    service._index_provider = None

    service.warm()


def test_collaboration_descriptor_rejects_old_permission_fields() -> None:
    """协作描述保留普通属性并拒绝旧权限字段"""
    store = CollaborationDescriptorStore()
    value = {"schema": "tfi.collaboration-descriptor", "resource_id": "resident_0123456789ab",
             "attributes": {"retained": True}}
    assert store.normalize(value)["attributes"] == value["attributes"]
    for field in ("visibility", "resource_capabilities", "capabilities"):
        with pytest.raises(ValueError):
            store.normalize({**value, "attributes": {**value["attributes"], field: []}})
