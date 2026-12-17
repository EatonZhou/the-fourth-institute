"""DeleteProject commits once; projections and relations retry from its receipt.

:module: spec.design-governance
:design: decision_4aa13bc21e8e
"""
from management_portal.features.paper import metadata
from tests.support.directory_task_support import run_directory_tasks
import json
from types import SimpleNamespace

import pytest

from management_common import feature_contributions
from management_portal.resources import isa, project_deletion_effects as effects, project_deletion_plan
from management_portal.resources.registry_store import get_registry_store
from management_portal.society_service import project_domain
from tests.support.project_deletion_test_support import _configure_project, finish_project_cleanup


def project_hooks(monkeypatch, callback):
    contributions = feature_contributions.contributions
    monkeypatch.setattr(feature_contributions, 'contributions',
                        lambda key: callback(key) if key.startswith('project.') else contributions(key))


@pytest.fixture
def deletion(monkeypatch, tmp_path):
    root, registry, _, _ = _configure_project(monkeypatch, tmp_path)
    from management_portal import society_service
    service = society_service.get_society_service()
    monkeypatch.setattr(service, 'project', project_domain)
    monkeypatch.setattr(society_service, 'get_society_service', lambda: service)
    project_hooks(monkeypatch, lambda key: [])
    monkeypatch.setattr(project_deletion_plan, '_index', lambda entry: None)
    inv = SimpleNamespace(caller='alice', argument=lambda key: 'Example')
    return root, inv


def test_entry_uses_owner_transaction_without_resource_index_queries(deletion, monkeypatch):
    root, inv = deletion
    from management_portal.resources.workspace.store import get_workspace_store
    from management_portal.resources.directory.registrations import is_deleted
    workspace = root / 'workspace'
    workspace.mkdir()
    get_workspace_store().ensure('workspace_aaaaaaaaaaaa', str(workspace))
    rid = 'repo_aaaaaaaaaaaa'
    registry = get_registry_store()
    with registry.writer('repo') as writer:
        writer.put('repo', rid, {'id': rid, 'checkouts': [{'path': str(root / 'repo'), 'owner_id': rid}]})
    monkeypatch.setattr(isa, '_service', lambda: pytest.fail('Deletion must not query/unregister each index record'))
    result = isa.delete_project(inv)
    assert result['registration_status'] == 'unregistered'
    assert rid in result['resource_ids']
    assert all(is_deleted(value) for value in ('Example', rid, 'workspace_aaaaaaaaaaaa'))
    assert not get_workspace_store().rows(['workspace_aaaaaaaaaaaa'])
    assert registry.get('repo', rid) is None
    assert root.exists()
    assert result['directory_cleanup']


@pytest.mark.parametrize('failed_effect', ['relations', 'permissions', 'avatar', 'index'])
def test_effect_failure_keeps_committed_identity_and_retries_durably(deletion, monkeypatch, failed_effect):
    root, inv = deletion
    from management_portal.resources.directory.registrations import is_deleted
    calls = []
    def fail(entry):
        calls.append('failed')
        raise OSError('effect unavailable')
    if failed_effect == 'relations':
        project_hooks(monkeypatch, lambda key: [('test', fail)] if key == 'project.relations' else [])
    elif failed_effect == 'avatar':
        project_hooks(monkeypatch, lambda key: [('presentation', {'avatar': fail})]
                      if key == 'project.deletion_effects' else [])
    else:
        monkeypatch.setattr(project_deletion_plan, '_' + failed_effect, fail)
    result = isa.delete_project(inv)
    assert result['registration_status'] == 'unregistered'
    assert result['effects']['status'] == 'pending'
    assert is_deleted('Example')
    with pytest.raises(Exception, match='effect unavailable'):
        finish_project_cleanup('Example', monkeypatch)
    assert 'effect unavailable' in effects.status_for_actor('Example', inv.caller)['effects']['errors']['cleanup']
    if failed_effect == 'relations':
        project_hooks(monkeypatch, lambda key: [('test', lambda entry: ['kept-object'])] if key == 'project.relations' else [])
    elif failed_effect == 'avatar':
        project_hooks(monkeypatch, lambda key: [('presentation', {'avatar': lambda entry: calls.append('retried')})]
                      if key == 'project.deletion_effects' else [])
    else:
        monkeypatch.setattr(project_deletion_plan, '_' + failed_effect, lambda entry: calls.append('retried'))
    # Simulate another process using the durable receipt and no external grants.
    finish_project_cleanup('Example', monkeypatch)
    entry = effects.status_for_actor('Example', inv.caller)
    assert entry['effects']['status'] == 'complete'
    assert entry['effects']['attempts'] == 2
    assert isa.delete_project(inv)['registration_status'] == 'unregistered'
    assert len(calls) == (1 if failed_effect == 'relations' else 2)
    assert root.exists()


def test_failed_registration_rolls_back_nested_resources_and_receipt(deletion, monkeypatch):
    root, inv = deletion
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.resources import project_registry
    from management_portal.resources.directory.registrations import is_deleted
    from management_portal.hatg.contracts import InstructionError
    rid = 'repo_bbbbbbbbbbbb'
    registry = get_registry_store()
    with registry.writer('repo') as writer:
        writer.put('repo', rid, {'id': rid, 'checkouts': [{'path': str(root / 'repo'), 'owner_id': rid}]})
    def fail(*args, **kwargs):
        raise OSError('queue unavailable')
    from management_common.directory.cleanup_store import DirectoryCleanupStore
    monkeypatch.setattr(DirectoryCleanupStore, 'enqueue', fail)
    with pytest.raises(InstructionError) as error:
        isa.delete_project(inv)
    assert error.value.commit_state == 'not_committed'
    assert registry.get('repo', rid) is not None
    assert project_registry.load()['projects']
    assert not is_deleted(rid)
    assert effects.receipt_for_actor('Example', inv.caller) is None


def test_paper_objects_survive_relation_removal(deletion, monkeypatch, tmp_path):
    _, inv = deletion
    from management_portal.features.paper import store as paper_store
    manifests = {}
    for name, projects in {'only': ['Example'], 'shared': ['Example', 'Other'], 'other': ['Other']}.items():
        path = tmp_path / 'papers/items/2026' / name
        path.mkdir(parents=True)
        metadata.save_manifest(tmp_path / 'papers', path, {'paper_id': 'paper_' + name, 'relations': {
            'projects': [{'project_id': item, 'relation': 'relevant'} for item in projects]}}, create=True)
        manifests[name] = path
    papers = paper_store.PaperStore(tmp_path / 'papers')
    project_hooks(monkeypatch, lambda key: [
        ('paper', lambda project: papers.replace_project(project, ''))] if key == 'project.relations' else [])
    result = isa.delete_project(inv)
    finish_project_cleanup('Example', monkeypatch)
    result = isa.delete_project(inv)
    assert sorted(result['unlinked']['paper']) == ['paper_only', 'paper_shared']
    assert {name: [item['project_id'] for item in papers.read_manifest(path)['relations']['projects']]
            for name, path in manifests.items()} == {'only': [], 'shared': ['Other'], 'other': ['Other']}


def test_project_receipt_replay_is_scoped_to_original_actor(deletion):
    _, inv = deletion
    isa.delete_project(inv)
    from management_portal.hatg.contracts import InstructionError
    inv.caller = 'another-user'
    with pytest.raises(InstructionError) as error:
        isa.delete_project(inv)
    assert error.value.code == 'instruction.not_found'


def test_delete_project_reads_package_manifests_and_reports_inflight_attempt(tmp_path, monkeypatch, record_property):
    from time import monotonic
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.features.paper import store as paper_store
    from tests.support.isa_test_support import ok

    root, _, _, _ = _configure_project(monkeypatch, tmp_path)
    papers = paper_store.PaperStore(tmp_path / 'papers')
    monkeypatch.setattr(paper_store, 'PAPER_STORE', papers)
    package = papers.items_root / '2026' / 'sample'
    attachment = package / 'experiment' / 'data'
    attachment.mkdir(parents=True)
    manifest = {'paper_id': 'paper_aaaaaaaaaaaa', 'relations': {'projects': [
        {'project_id': 'Example'}, {'project_id': 'Keep'}]}}
    original = json.dumps(manifest)
    metadata.save_manifest(papers.root, package, manifest, create=True)
    (attachment / 'manifest.json').write_text(original)

    read_manifest = papers.read_manifest
    def observe(path):
        assert path == package
        receipt = effects.status_for_actor('Example', 'sample_admin')
        assert receipt['effects']['status'] == 'pending' and receipt['effects']['attempts'] == 1
        return read_manifest(path)
    monkeypatch.setattr(papers, 'read_manifest', observe)

    args = {'project_id': 'Example'}
    start = monotonic()
    result = ok('DeleteProject', args, key='delete-sample')
    record_property('delete_seconds', monotonic() - start)
    finish_project_cleanup('Example', monkeypatch)
    receipt = ok('GetProjectDeletion', args)
    assert receipt['deletion_id'] == result['deletion_id']
    assert receipt['effects']['status'] == 'complete', receipt['effects']
    assert receipt['effects']['completed']['relation:paper'] == [manifest['paper_id']]
    assert read_manifest(package)['relations']['projects'] == [{'project_id': 'Keep'}]
    assert (attachment / 'manifest.json').read_text() == original
    queue = get_directory_cleanup_store()
    item, = queue.status(owner_id='Example')
    assert item['operation_id'] == receipt['deletion_id']
    run_directory_tasks(queue, cleanup_id=item['cleanup_id'])
    assert queue.status(cleanup_id=item['cleanup_id'])[0]['status'] == 'completed'
    assert not root.exists()
    record_property('deletion_id', receipt['deletion_id'])
    record_property('completed_effects', sorted(receipt['effects']['completed']))
    record_property('cleanup_id', item['cleanup_id'])


def test_project_provider_refuses_unregistration_of_live_project(deletion):
    from management_portal.resources.providers import project as provider
    providers = {}
    provider.install_mutation_provider(SimpleNamespace(
        register_mutation_provider=lambda resource_type, **handlers: providers.update({resource_type: handlers})))
    with pytest.raises(ValueError, match='DeleteProject'):
        providers['project']['unregister']('Example', actor='alice')
    assert providers['project']['unregister']('Gone', actor='alice') == {'resource_id': 'Gone', 'deleted': True}


def test_relation_retries_delegate_to_original_feature_owner(deletion, monkeypatch):
    _, inv = deletion
    calls = []
    def unlink(project_id):
        calls.append(project_id)
        raise OSError('map owner unavailable')
    project_hooks(monkeypatch, lambda key: [('projects', unlink)] if key == 'project.relations' else [])
    result = isa.delete_project(inv)
    assert result['effects']['status'] == 'pending'
    with pytest.raises(Exception, match='map owner unavailable'):
        finish_project_cleanup('Example', monkeypatch)
    project_hooks(monkeypatch, lambda key: [('projects', lambda project_id: ['direction_kept'])] if key == 'project.relations' else [])
    finish_project_cleanup('Example', monkeypatch)
    assert isa.delete_project(inv)['unlinked']['projects'] == ['direction_kept']
    assert calls == ['Example']
