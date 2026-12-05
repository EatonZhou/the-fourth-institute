"""Shared test fixtures for paper reader hooks."""

import json
import pytest
from management_portal.features.paper import store as paper_store; from management_portal.web import web_resources
from management_portal.resources.directory.registrations import register_owned


def setup_paper(tmp_path, monkeypatch):
    paper = 'paper_0123456789ab'
    bundle = tmp_path / 'bundle'; bundle.mkdir()
    (bundle / 'paper.pdf').write_bytes(b'%PDF-1.4\nsynthetic')
    (bundle / 'manifest.json').write_text(json.dumps({'paper_id': paper, 'title': 'Synthetic', 'files': {'pdf': 'paper.pdf'}}))
    register_owned('paper', paper, [bundle])
    store = paper_store.PaperStore(tmp_path)
    monkeypatch.setattr(paper_store, 'PAPER_STORE', store)
    monkeypatch.setattr(store, 'rebuild_fingerprint_index', lambda: {})
    monkeypatch.setattr(store, 'manifest_paths', lambda: pytest.fail('full scan'))
    monkeypatch.setattr(web_resources, '_require_resource', lambda p, a: None)
    return paper, bundle, store


def reader_cleanup(paper):
    """Resolve the step from the durable task created by unregister_owned."""
    from management_common.state import deletions
    from management_common.tasks import store

    with store.database().read() as conn:
        marker = deletions.get(conn, 'paper', paper)
        task = store.read_task(conn, 'deletion-cleanup.resource', marker['cause'])
    step = 'reader:paper'
    assert step in task['payload']['steps']
    route = deletions.cleanup_routes()[step]
    assert route.service == task['payload']['routes'][step] == 'ResourceService'
    objects = [o for o in task['payload']['objects'] if o['kind'] == 'paper']
    assert any(o['resource_id'] == paper for o in objects)
    return route, objects, marker['cause']
