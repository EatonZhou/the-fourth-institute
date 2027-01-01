"""
:module: resource.service
"""
from tests.support.repo_case import repo_case_path  # noqa: F401 - disposable tmp_path
from tests.support.directory_task_support import run_directory_tasks
from pathlib import Path

import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_portal.resources import resource_identity_backend as repos
from management_portal.resources.registry_store import get_registry_store
from tests.support.resource_identity_backend_test_support import _make_repo


def test_scan_prunes_nested_exclusions_and_checks_only_possible_markers(tmp_path, monkeypatch):
    excluded = tmp_path / 'excluded'
    nested = excluded / 'child'
    nested.mkdir(parents=True)
    (nested / '.git').mkdir()
    ordinary = tmp_path / 'ordinary'
    ordinary.mkdir()
    sibling = tmp_path / 'excluded-sibling'
    sibling.mkdir()
    marker = sibling / '.git'
    marker.write_text('invalid gitfile')
    probes = []
    original = Path.stat

    def stat(path, *args, **kwargs):
        if path.name == '.git':
            probes.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', stat)
    checkouts, errors = repos.discover_git_checkouts([tmp_path, nested], excluded_roots=[excluded])
    assert checkouts == []
    assert [item['path'] for item in errors] == [str(marker)]
    assert set(probes) == {marker}


def test_empty_and_overlapping_scan_roots(tmp_path, monkeypatch):
    nested = tmp_path / 'outer' / 'nested'
    nested.mkdir(parents=True)
    marker = nested / '.git'
    marker.write_text('invalid gitfile')
    monkeypatch.setattr(repos, 'DEFAULT_SCAN_ROOTS', (tmp_path,))
    assert repos.discover_git_checkouts([]) == ([], [])
    expected = repos.discover_git_checkouts()
    assert [item['path'] for item in expected[1]] == [str(marker)]
    assert repos.discover_git_checkouts([tmp_path, nested, nested]) == expected
    assert repos.discover_git_checkouts([nested, tmp_path]) == expected


def test_empty_repo_sync_does_not_load_registries(tmp_path, monkeypatch):
    def unexpected(*args):
        pytest.fail('empty scan loaded a registry')

    monkeypatch.setattr(get_registry_store(), 'documents', unexpected)
    monkeypatch.setattr(repos, '_project_roots', unexpected)
    report = repos.scan_and_sync_repo_registry([tmp_path], apply=True)
    assert report['checkout_count'] == report['logical_repo_count'] == 0
    assert report['created'] == report['updated'] == report['unchanged'] == []


def test_reconcile_distinguishes_article_roots_descendants_and_siblings(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from management_portal.resources import resource_auto_registration as auto

    article = tmp_path / 'paper'
    paths = [article, article / 'nested', tmp_path / 'paper-other']
    for path in paths:
        path.mkdir()
    source = Mock()
    source.discover_roots.return_value = ([{'path': str(article)}], [])
    source.records.return_value = ([{'roots': [{'path': str(article)}]}], [])
    monkeypatch.setattr(auto, 'contribution', lambda _: source)
    monkeypatch.setattr(auto.project_registry, 'project_roots', lambda: [('synthetic', tmp_path)])
    service = Mock()
    registrar = auto.ResourceAutoRegistrar(service=service)
    records = [{'id': f'repo_{i:012x}', 'source_kind': 'exported_tree', 'canonical_checkout': str(path)}
               for i, path in enumerate(paths)]
    monkeypatch.setattr(registrar, '_repo_records', lambda _: records)
    report = registrar.reconcile()
    assert report['removed'] == [record['id'] for record in records[:2]]
    assert not report['resource_errors']
    service.register.assert_not_called()


@pytest.mark.parametrize("apply", [False, True])
def test_repo_sync_checks_suppressions_for_discovered_paths_only(tmp_path, monkeypatch, apply):
    root = tmp_path / 'ignored'
    _make_repo(root, 'https://example.invalid/ignored.git')
    store = get_registry_store()
    with store.writer('auto_registration_ignore') as writer:
        for path in (root, tmp_path / 'other'):
            writer.put('auto_registration_ignore', 'repo:' + str(path.resolve()),
                       {'resource_type': 'repo', 'path': str(path)})

    from management_portal.resources.registry_store import RegistryWriter
    source = RegistryWriter if apply else type(store)
    get_many = source.get_many
    reads = []

    def read(self, collection, ids):
        records = get_many(self, collection, ids)
        if collection == 'auto_registration_ignore':
            reads.extend(records)
        return records

    monkeypatch.setattr(source, 'get_many', read)
    report = repos.scan_and_sync_repo_registry([root], apply=apply)
    assert report['checkout_count'] == 1
    assert report['created_count'] == report['updated_count'] == report['unchanged_count'] == 0
    assert reads == ['repo:' + str(root.resolve())]


def test_repeat_registration_uses_matched_id_without_reloading_collection(tmp_path, monkeypatch):
    root = tmp_path / 'checkout'
    root.mkdir()
    repos.initialize_git_checkout(root)
    first = repos.register_repo_checkout(root)
    store = get_registry_store()
    original = store.documents
    reads = []

    def documents(collection):
        if collection == repos.REPO_COLLECTION:
            reads.append(collection)
        return original(collection)

    monkeypatch.setattr(store, 'documents', documents)
    assert repos.register_repo_checkout(root) == first
    assert len(reads) <= 1


def test_repo_detach_preserves_checkout_and_child(tmp_path):
    root = tmp_path / 'outer'
    _make_repo(root, 'https://example.invalid/outer.git')
    record = repos.register_repo_checkout(root)
    child = root / 'inner'
    _make_repo(child, 'https://example.invalid/inner.git')
    nested = repos.register_repo_checkout(child)
    assert repos.unregister_repo(record['id'], preserve_files=True)['cleanup_ids'] == []
    assert get_registry_store().get('repo', record['id']) is None
    assert get_registry_store().get('repo', nested['id'])
    assert not get_directory_cleanup_store().pending_at(root)
    assert (root / '.git').exists() and (child / '.git').exists()


def test_repo_scan_records_owner_and_delete_is_durable(tmp_path):
    root = tmp_path / 'repo'
    _make_repo(root, 'https://example.invalid/protocol.git')
    record = repos.scan_and_sync_repo_registry([root], apply=True)['created'][0]
    assert 'origin' not in record['checkouts'][0]
    assert record['checkouts'][0]['owner_id'] == record['id']
    repos.unregister_repo(record['id'])
    assert get_registry_store().get('repo', record['id']) is None
    assert root.exists()
    queue = get_directory_cleanup_store()
    assert queue.pending_at(root)
    assert repos.scan_and_sync_repo_registry([root], apply=True)['created_count'] == 0
    run_directory_tasks(queue)
    assert not root.exists()


def test_repo_registration_retains_owner_on_scan_and_deletes_owned_checkout(tmp_path):
    root = tmp_path / 'registered'
    _make_repo(root, 'https://example.invalid/registered.git')
    record = repos.register_repo_checkout(root)
    assert 'origin' not in record['checkouts'][0]
    assert record['checkouts'][0]['owner_id'] == record['id']
    repos.scan_and_sync_repo_registry([root], apply=True)
    assert repos.get_repo_record(record['id'])['checkouts'] == record['checkouts']
    repos.unregister_repo(record['id'])
    assert root.exists()
    assert get_directory_cleanup_store().pending_at(root)
    assert repos.scan_and_sync_repo_registry([root], apply=True)['created_count'] == 0
    run_directory_tasks(get_directory_cleanup_store())
    assert not root.exists()


def test_pending_checkout_does_not_hide_sibling_from_scan(tmp_path):
    pending, sibling = tmp_path / 'pending', tmp_path / 'sibling'
    _make_repo(pending, 'https://example.invalid/pending.git')
    record = repos.scan_and_sync_repo_registry([pending], apply=True)['created'][0]
    repos.unregister_repo(record['id'])
    _make_repo(sibling, 'https://example.invalid/sibling.git')
    report = repos.scan_and_sync_repo_registry([tmp_path], apply=True)
    assert len(report['created']) == 1
    assert report['created'][0]['canonical_checkout'] == str(sibling)


def test_repo_enqueue_failure_rolls_back_object_transaction(tmp_path, monkeypatch):
    from management_portal.resources.directory import registrations as directory_registrations

    root = tmp_path / 'repo'
    _make_repo(root, 'https://example.invalid/rollback.git')
    record = repos.scan_and_sync_repo_registry([root], apply=True)['created'][0]
    def fail(*args, **kwargs):
        raise RuntimeError('queue unavailable')
    monkeypatch.setattr(directory_registrations, 'enqueue_directory_cleanup', fail)
    with pytest.raises(RuntimeError, match='queue unavailable'):
        repos.unregister_repo(record['id'])
    assert get_registry_store().get('repo', record['id']) is not None


def test_outer_owner_removes_nested_registration(tmp_path):
    from management_portal.resources.directory.registrations import register_owned, unregister_owned, is_deleted
    outer = tmp_path / 'package'
    nested = outer / 'nested'
    nested.mkdir(parents=True)
    (nested / 'data').write_text('nested resource content')
    register_owned('knowledge', 'experiment_111111111111', [outer])
    register_owned('knowledge', 'skill_111111111111', [nested])
    unregister_owned('knowledge', 'experiment_111111111111')
    assert is_deleted('skill_111111111111')
    assert get_registry_store().get('knowledge', 'skill_111111111111') is None
    run_directory_tasks(get_directory_cleanup_store())
    assert not outer.exists()


def test_repo_deletion_cleans_all_owned_checkouts(tmp_path):
    first, second = tmp_path / 'registered', tmp_path / 'scanned'
    for path in (first, second):
        _make_repo(path, 'https://example.invalid/mixed.git')
    record = repos.register_repo_checkout(first)
    repos.scan_and_sync_repo_registry([second], apply=True)
    record = repos.get_repo_record(record['id'])
    assert {Path(item['path']).name for item in record['checkouts']} == {'registered', 'scanned'}
    assert all(item['owner_id'] == record['id'] and 'origin' not in item for item in record['checkouts'])
    repos.unregister_repo(record['id'])
    run_directory_tasks(get_directory_cleanup_store())
    assert not first.exists() and not second.exists()


def test_paper_deletion_cleans_created_and_registered_files(tmp_path):
    from management_portal.features.paper.store import PaperStore
    from management_portal.resources.directory.registrations import register_owned
    store = PaperStore(tmp_path / 'papers')
    paper = store.register({'title': 'Created', 'id': 'paper_111111111111'}, '')
    path = Path(paper['_store_root'])
    result = store.delete_paper(paper['id'])
    assert result['cleanup_ids'] and path.exists()
    assert store.paper_by_id(paper['id']) is None
    assert not store.all_papers()
    run_directory_tasks(get_directory_cleanup_store())
    assert not path.exists()
    registered = tmp_path / 'papers' / 'items' / '2026' / 'registered'
    register_owned('paper', 'paper_222222222222', [registered])
    store.write_manifest({'title': 'Registered', 'id': 'paper_222222222222'}, registered)
    assert store.delete_paper('paper_222222222222')['cleanup_ids']
    assert registered.exists()
    assert not store.all_papers()
    run_directory_tasks(get_directory_cleanup_store())
    assert not registered.exists()


@pytest.mark.parametrize('entrypoint', ['scan', 'register'])
def test_article_deletion_cleans_registered_roots(tmp_path, entrypoint):
    from management_portal.features.article import registration as article_registration, registry as article_registry
    path = tmp_path / 'article'
    path.mkdir()
    (path / 'main.md').write_text('# Directory protocol manuscript\n\nText')
    if entrypoint == 'scan':
        record = article_registration.scan_and_sync_article_registry([path], apply=True)['created'][0]
    else:
        record = article_registration.register_article(path)
    assert 'origin' not in record['roots'][0]
    assert record['roots'][0]['owner_id'] == record['id']
    article_registration.unregister_article(record['id'])
    with pytest.raises(KeyError):
        article_registry.get_article_record(record['id'])
    assert article_registration.scan_and_sync_article_registry([path], apply=True)['created_count'] == 0
    run_directory_tasks(get_directory_cleanup_store())
    assert not path.exists()


def test_file_ownership_preserves_unregistered_sibling_content(tmp_path):
    from management_portal.resources.directory.registrations import register_owned, unregister_owned

    primary = tmp_path / 'entry.md'
    primary.write_text('owned document')
    companions = tmp_path / 'decision_111111111111'
    companions.mkdir()
    (companions / 'attachment').write_text('owned attachment')
    sibling = tmp_path / 'unregistered.md'
    sibling.write_text('unregistered sibling')
    register_owned('knowledge', 'decision_111111111111', [primary, companions])
    unregister_owned('knowledge', 'decision_111111111111')
    assert get_registry_store().get('knowledge', 'decision_111111111111') is None
    run_directory_tasks(get_directory_cleanup_store())
    assert not primary.exists() and not companions.exists()
    assert sibling.read_text() == 'unregistered sibling'


def test_file_owner_cleanup_failure_does_not_restore_registration(tmp_path, monkeypatch):
    from management_common.directory import cleanup_store as cleanup
    from management_portal.resources.directory.registrations import register_owned, unregister_owned, is_deleted
    root = tmp_path / 'package'
    root.mkdir()
    register_owned('knowledge', 'skill_111111111111', [root])
    unregister_owned('knowledge', 'skill_111111111111')
    def occupied(path):
        raise PermissionError('open file')
    monkeypatch.setattr(cleanup, 'remove_path', occupied)
    outcome, = run_directory_tasks(get_directory_cleanup_store())
    assert outcome['status'] == 'retry'
    assert get_registry_store().get('knowledge', 'skill_111111111111') is None
    assert is_deleted('skill_111111111111')
    assert register_owned('knowledge', 'skill_111111111111', [root], scanning=True) is None
    with pytest.raises(cleanup.DirectoryPendingCleanup):
        register_owned('knowledge', 'skill_222222222222', [root])


@pytest.mark.parametrize('kind', ['skill', 'paper'])
def test_retired_owner_is_not_preserved_as_a_scan_parse_failure(tmp_path, monkeypatch, kind):
    from management_portal.resources.directory.registrations import register_owned, unregister_owned
    from management_portal.resources.resource_index_knowledge import SkillPackageAdapter
    from management_portal.features.paper.resource_index import PaperManifestAdapter
    root = tmp_path / kind
    root.mkdir()
    resource_id = kind + '_111111111111'
    collection = 'paper' if kind == 'paper' else 'knowledge'
    register_owned(collection, resource_id, [root])
    unregister_owned(collection, resource_id)
    adapter = PaperManifestAdapter() if kind == 'paper' else SkillPackageAdapter()
    monkeypatch.setattr(adapter, 'owns_path', lambda path: True)
    assert not adapter.protects_missing_source({'resource_id': resource_id}, root)


def test_paper_provider_reports_cleanup_receipt(monkeypatch):
    from unittest.mock import Mock
    from management_portal.features.paper import resources as paper_resources, store as paper_store
    from management_portal.features.paper import resource_provider as paper
    service = Mock()
    paper.install_mutation_provider(service)
    handler = service.register_mutation_provider.call_args.kwargs['unregister']
    monkeypatch.setattr(paper_store, '_paper_by_id', Mock(side_effect=[{'id': 'paper_111111111111'}, None]))
    monkeypatch.setattr(paper_resources, 'delete_paper', lambda *a: {
        'store': {'cleanup_ids': ['cleanup_test']}, 'projection_cleanup_errors': [],
    })
    assert handler('paper_111111111111')['cleanup_ids'] == ['cleanup_test']
