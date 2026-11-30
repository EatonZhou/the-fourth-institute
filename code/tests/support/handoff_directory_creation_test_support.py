"""Shared test fixtures for handoff directory creation."""

from pathlib import Path
from management_portal.society_service.lineage import handoffs as lineage_handoffs, lifecycle as lineage_lifecycle
from management_portal.society_service.lineage import resident_workspaces as lineage_resident_workspaces
from tests.support.lineage_backend_test_support import sample_lineage_payload


def copy_item(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'file').write_text('source content')
    return {'source': {'path': str(source)},
            'transfer': {'mode': 'copy', 'method': 'filesystem_copy'},
            'target': {'path': str(tmp_path / 'target')}}


def draft(lineage_store, tmp_path, method='filesystem_copy'):
    payload = sample_lineage_payload()
    payload['edges'] = []
    lineage = lineage_lifecycle.create_lineage(payload, 'sample_admin')
    lid = lineage['lineage_id']
    source, target = [node['id'] for node in payload['nodes']]
    view = lineage_resident_workspaces.get_node_workspaces(lid, source, 'sample_admin')
    root = next(root for root in view['workspaces'] if root['is_default_cwd'])
    Path(root['path']).mkdir(parents=True, exist_ok=True)
    (Path(root['path']) / 'handoff-fixture').write_text('copy me')
    if method == 'git_worktree':
        from tests.support.lineage_handoff_backend_test_support import _git
        repo = Path(root['path'])
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'config', 'user.name', 'Fixture')
        _git(repo, 'config', 'user.email', 'fixture@example.invalid')
        _git(repo, 'add', '.')
        _git(repo, 'commit', '-m', 'fixture')
    handoff = lineage_handoffs.create_handoff(lid, {
        'source_resident_id': source, 'target_resident_id': target,
        'items': [{'transfer': {'mode': 'copy', 'method': method,
                                'parameters': {'branch': 'handoff-copy'} if method == 'git_worktree' else {}}}],
    }, 'sample_admin')['handoff']
    return lid, handoff, target, root
