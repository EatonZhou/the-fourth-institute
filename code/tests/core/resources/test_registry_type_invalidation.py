"""Type-local resource and collaboration registry scans and legacy checkpoints.

:module: resource.service
"""
from types import SimpleNamespace

import pytest

from management_portal.resources import tool_store
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.resources.resource_index_adapters import LEGACY_CORE_FINGERPRINT
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.shared.resource_index_refresh import AdapterLayer
from management_portal.society_service.shared.resource_index_store import IndexStore
from management_portal.workbench.integration import resource_index_registries as registries
from tests.support.registry_support import put_registry_document


def changed(before, after):
    return {kind for kind in before.keys() | after.keys() if before.get(kind) != after.get(kind)}


@pytest.mark.parametrize('plugins,expected', [
    (False, '728b4a78bf4827a9741c7196af4bd6dbbc4d8c37e77239982d81309d9eb6e2d7'),
    (True, 'c626f25c4015eb2db5776788b1be4f0c5fd4694c7ee181b848684b6b1ebbafba'),
])
def test_published_legacy_checkpoints(plugins, expected, monkeypatch):
    registry = registries.get_registry_store()
    monkeypatch.setattr(registry, 'revisions', lambda keys: {key: len(key) + 20 for key in keys})
    contributions = [entry for entry in registries.contributions('resource.registry_projection')
                     if plugins and entry[1].resource_type in {'article', 'report', 'deliverable'}]
    if plugins and len(contributions) != 3:
        pytest.skip('full 1b14ceef1 plugin set is not installed')
    monkeypatch.setattr(registries, 'contributions', lambda hook: contributions)
    adapter = registries.ResourceRegistryAdapter()
    assert adapter.legacy_fingerprint() == expected
    # aibackend came after these snapshots: it changes no published fingerprint and is in none of them.
    published = set(adapter.resource_types) - {'aibackend'}
    assert adapter.legacy_compatible_types() == published
    monkeypatch.setattr(adapter.projections['repo'], 'projection_version', '2')
    assert adapter.legacy_fingerprint() == expected
    assert adapter.legacy_compatible_types() == published - {'repo'}
    collaboration = registries.CollaborationRegistryAdapter()
    assert collaboration.legacy_fingerprint() == 'dcc65c87a9a6c4f6b144fa7baabed09f31e64e04aaa7d6834dce1ed0179f0552'


def test_registry_scans_and_fingerprints_are_local(monkeypatch):
    adapter = registries.ResourceRegistryAdapter()
    registry = registries.get_registry_store()
    fingerprints = adapter.type_fingerprints()
    physical_reads = []
    read_documents = registry.documents
    def documents(collection):
        physical_reads.append(collection)
        return read_documents(collection)
    monkeypatch.setattr(registry, 'documents', documents)
    tool_source = adapter.projections['tool']
    real_tools = tool_source.documents
    def tools():
        physical_reads.append('typed tool')
        return real_tools()
    monkeypatch.setattr(tool_source, 'documents', tools)
    rid = 'tool_0123456789ab'
    tool_store.register_tool({'title': 'Tool', 'description': 'test', 'usage': 'Read'}, resource_id=rid, actor='alice')
    assert changed(fingerprints, adapter.type_fingerprints()) == {'tool'}
    full, state = adapter.scan()
    for kind, source in adapter.projections.items():
        physical_reads.clear()
        rows, partial = adapter.scan_types({kind})
        assert physical_reads == ['typed tool' if kind == 'tool' else source.collection]
        assert rows == [record for record in full if record['resource_type'] == kind]
        assert partial == {kind + '_count': state[kind + '_count'], 'resource_errors': []}
        before = adapter.type_fingerprints()
        with monkeypatch.context() as m:
            m.setattr(source, 'projection_version', 'next', raising=False)
            assert changed(before, adapter.type_fingerprints()) == {kind}
    physical_reads.clear()
    assert adapter.scan_types(set()) == ([], {'resource_errors': []})
    assert not physical_reads
    monkeypatch.setattr(registries, 'contributions', lambda hook: ())
    bare = registries.ResourceRegistryAdapter().type_fingerprints()
    assert bare == {kind: adapter.type_fingerprints()[kind] for kind in ('repo', 'tool', 'aibackend')}


def test_collaboration_scans_and_fingerprints_are_local(tmp_path, monkeypatch):
    adapter = registries.CollaborationRegistryAdapter()
    before = adapter.type_fingerprints()
    owner = CollaborationDescriptorStore()
    for kind in ('lineage', 'resident', 'family'):
        owner.put({'resource_id': kind + '_0123456789ab', 'title': kind})
        after = adapter.type_fingerprints()
        assert changed(before, after) == {kind}
        before = after
    workspaces = get_workspace_store()
    wid = 'workspace_0123456789ab'
    workspaces.ensure(wid, str(tmp_path / 'directory'))
    assert changed(before, adapter.type_fingerprints()) == {'workspace'}
    previous = adapter.type_fingerprints()
    with workspaces.database.transaction() as conn:
        workspaces.mark_deleted(wid, deleted_at='2036-10-01T00:00:00Z', deleted_by='test', connection=conn)
    assert changed(previous, adapter.type_fingerprints()) == {'workspace'}
    full, state = adapter.scan()
    reads = []
    original = CollaborationDescriptorStore.list
    def listing(store, kind):
        reads.append(kind)
        return original(store, kind)
    monkeypatch.setattr(CollaborationDescriptorStore, 'list', listing)
    for kind in adapter.resource_types:
        reads.clear()
        rows, partial = adapter.scan_types({kind})
        assert reads == [kind]
        assert rows == [row for row in full if row['resource_type'] == kind]
        assert partial == {'counts': {kind: state['counts'][kind]}, 'resource_errors': []}
        before = adapter.type_fingerprints()
        with monkeypatch.context() as m:
            m.setitem(adapter.projection_versions, kind, 'next')
            assert changed(before, adapter.type_fingerprints()) == {kind}
            assert adapter.legacy_compatible_types() == adapter.resource_types - {kind}
    reads.clear()
    assert adapter.scan_types(set()) == ([], {'counts': {}, 'resource_errors': []})
    assert not reads


@pytest.mark.parametrize('bump_before_adoption', [False, True])
@pytest.mark.parametrize('factory,target', [
    (registries.ResourceRegistryAdapter, 'tool'),
    (registries.CollaborationRegistryAdapter, 'resident'),
])
def test_adopt_legacy_snapshot_then_rebuild_only_changed_type(factory, target, bump_before_adoption, monkeypatch):
    adapter = factory()
    store = IndexStore()
    rows, state = adapter.scan()
    store.publish_snapshot(adapter.name, rows, {**state, 'fingerprint': adapter.legacy_fingerprint(),
                                                'projection_code_fingerprint': LEGACY_CORE_FINGERPRINT})
    layer = AdapterLayer(store, [adapter], start_worker=False)
    calls = []
    scan = adapter.scan_types
    def track(kinds):
        calls.append(set(kinds))
        return scan(kinds)
    monkeypatch.setattr(adapter, 'scan_types', track)
    # A type added after the published snapshots is in none of them: adoption scans it, and only it.
    added = set(adapter.resource_types) - adapter.legacy_compatible_types()
    try:
        if not bump_before_adoption:
            assert not layer.refresh_now(adapter.name)['changed']
            assert calls == ([added] if added else [])
            calls.clear()
            added = set()
            assert store.adapter_source_state(adapter.name)['type_fingerprints'] == adapter.type_fingerprints()
        if target == 'resident':
            monkeypatch.setitem(adapter.projection_versions, target, '2')
        else:
            monkeypatch.setattr(adapter.projections[target], 'projection_version', '2')
        assert layer.refresh_now(adapter.name)['scanned']
        assert calls == [{target} | added]
        new_state = store.adapter_source_state(adapter.name)
        assert new_state['type_fingerprints'] == adapter.type_fingerprints()
        for key in state.keys() - {'resource_errors'}:
            assert new_state[key] == state[key]
    finally:
        layer.stop()


def test_removing_and_restoring_article_updates_only_its_rows_counts_and_errors(monkeypatch):
    installed = registries.ResourceRegistryAdapter()
    if 'article' not in installed.projections:
        pytest.skip('Article provider is required for the plugin removal test')
    article_collection = installed.projections['article'].collection
    article_id = 'article_0123456789ab'
    bad_id = 'article_0123456789ac'
    put_registry_document(article_collection, article_id, {'id': article_id, 'title': 'Retained by the owner'})
    put_registry_document(article_collection, bad_id, {'id': article_id})
    entries = registries.contributions('resource.registry_projection')
    monkeypatch.setattr(registries, 'contributions',
                        lambda hook: [entry for entry in entries if entry[1].resource_type != 'article'])
    without_article = registries.ResourceRegistryAdapter()

    store = IndexStore()
    rows, initial = installed.scan()
    assert initial['article_count'] == 1
    assert initial['resource_errors'] == [{'resource_type': 'article', 'resource_id': bad_id,
                                           'error': f'registry id mismatch: {bad_id}'}]
    store.publish_snapshot(installed.name, rows, {**initial, 'type_fingerprints': installed.type_fingerprints()})
    baseline = store.records_for_adapter(installed.name)
    registry = registries.get_registry_store()
    read_documents = registry.documents
    reads = []

    def documents(collection):
        reads.append(collection)
        return read_documents(collection)

    monkeypatch.setattr(registry, 'documents', documents)
    tools = installed.projections['tool']
    monkeypatch.setattr(type(tools), 'documents', lambda self: pytest.fail('unexpected Tool owner read'))
    for adapter, expected_reads in ((without_article, []), (installed, [article_collection])):
        layer = AdapterLayer(store, [adapter], start_worker=False)
        try:
            reads.clear()
            assert layer.refresh_now(adapter.name)['scanned']
            assert reads == expected_reads
            expected = [row for row in baseline if row['resource_type'] in adapter.resource_types]
            indexed = store.records_for_adapter(adapter.name)
            assert {row['resource_id']: row for row in indexed} == {row['resource_id']: row for row in expected}
            state = store.adapter_source_state(adapter.name)
            counts = {k: v for k, v in state.items() if k in initial and k.endswith('_count')}
            assert counts == {k + '_count': initial[k + '_count'] for k in adapter.resource_types}
            errors = state.get('resource_errors', [])
            assert errors == (initial['resource_errors'] if 'article' in adapter.resource_types else [])
            assert state['resource_error_count'] == len(errors)
        finally:
            layer.stop()


def test_saved_search_keeps_the_published_source_stamp_format(monkeypatch):
    adapter = registries.SavedSearchAdapter()
    for revision in ('v1', 'v2'):
        monkeypatch.setattr(registries.semantic_search_store, 'fingerprint', lambda: revision)
        assert adapter.fingerprint() == LEGACY_CORE_FINGERPRINT + ':' + revision


def test_registry_migration_recognizes_only_its_published_members(monkeypatch):
    # Workbench had its own adapter in v1. Its name alone cannot identify a
    # v1 contribution to the resource registry.
    extra = SimpleNamespace(resource_type='workbench', collection='workbench')
    monkeypatch.setattr(registries, 'contributions', lambda hook: [('example', extra)])
    adapter = registries.ResourceRegistryAdapter()
    assert adapter.legacy_compatible_types() == {'repo', 'tool'}
    for field, value in [('collection', 'replacement_repos'), ('name', 'new_owner'), ('resource_types', {'extra'})]:
        with monkeypatch.context() as changes:
            changes.setattr(adapter.projections['repo'], field, value, raising=False)
            assert adapter.legacy_compatible_types() == {'tool'}


@pytest.mark.parametrize('factory,broken,target', [
    (registries.ResourceRegistryAdapter, 'tool', 'repo'),
    (registries.CollaborationRegistryAdapter, 'family', 'lineage'),
])
def test_partial_refresh_preserves_unscanned_type_errors(factory, broken, target, monkeypatch):
    adapter = factory()
    if broken == 'tool':
        source = adapter.projections[broken]
        monkeypatch.setattr(source, 'documents', lambda: {'invalid': {}})
    else:
        original = CollaborationDescriptorStore.list

        def list_items(store, kind):
            if kind == broken:
                return [{'resource_id': 'invalid'}]
            return original(store, kind)

        monkeypatch.setattr(CollaborationDescriptorStore, 'list', list_items)
    rows, state = adapter.scan()
    errors = state['resource_errors']
    assert [(item['resource_type'], item['resource_id']) for item in errors] == [(broken, 'invalid')]
    store = IndexStore()
    store.publish_snapshot(adapter.name, rows, {**state, 'type_fingerprints': adapter.type_fingerprints()})
    if target == 'repo':
        monkeypatch.setattr(adapter.projections[target], 'projection_version', '2')
    else:
        monkeypatch.setitem(adapter.projection_versions, target, '2')
    layer = AdapterLayer(store, [adapter], start_worker=False)
    try:
        assert layer.refresh_now(adapter.name)['scanned']
        after = store.adapter_source_state(adapter.name)
        assert after['resource_errors'] == errors
        assert after['resource_error_count'] == 1
    finally:
        layer.stop()
