"""Shared test fixtures for article restore preview."""

from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace
from management_common.state import deletions
import pytest
from tests.support.article_restore_evidence_test_support import register_original_article
from management_common.directory.cleanup_store import DirectoryCleanupStore
from management_portal.features.article import restore_preview as preview
from management_portal.resources.registry_store import get_registry_store
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.article_restore_evidence_test_support import ARTICLE, RESIDENT, ACTOR, SELECTOR, history_page


SOURCE = 'workspace_444444444444'


ADDRESS = SOURCE + '/file/source'


@pytest.fixture
def world(tmp_path, permissions, monkeypatch):
    return _world(tmp_path, permissions, monkeypatch)


@pytest.fixture
def registered_world(tmp_path, permissions, monkeypatch):
    register_original_article()
    return _world(tmp_path, permissions, monkeypatch)


def _world(tmp_path, permissions, monkeypatch):
    from management_portal.society_service.resident import deleted_history as resident_deleted_history
    from management_portal.resources.directory import registrations as directory_registrations
    project = tmp_path / 'project'
    project.mkdir()
    permissions.place(Fact('project', 'Project'), Fact('resident', RESIDENT), Fact('resident', ACTOR),
                      Fact('article', ARTICLE, {'project': 'Project'}), Fact('workspace', SOURCE))
    for resource, level in ((ARTICLE, '@admin'), (RESIDENT, '@admin'), (SOURCE, '@viewer'), ('Project', '@contributor')):
        permissions.grant(ACTOR, resource, level)
    permissions.grant('@principals', '@shared', '@viewer')
    registry = get_registry_store()
    with registry.database.transaction() as conn:
        deletions.record(conn, 'article', ARTICLE, cause='old-delete', deleted_by=ACTOR)
    queue = DirectoryCleanupStore()
    old = tmp_path / 'old'
    old.mkdir()
    with queue.database.transaction() as conn:
        cleanup = queue.enqueue(old, owner_id=ARTICLE, operation_id='original-delete', actor=ACTOR, connection=conn)
        conn.execute(f"""UPDATE {queue.tasks} SET state='succeeded',ended_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows}) AND task_id=%s""", (cleanup,))
    page = history_page()
    monkeypatch.setattr(resident_deleted_history, 'read_history', lambda *a, **kw: deepcopy(page))
    listing = json.dumps({'entries': [{'name': 'latest.pdf'}], 'truncated': False}).encode()
    pdf = b'%PDF-1.7\nrecovered original provided bytes'
    arguments = dict(article_id=ARTICLE, **SELECTOR, source_address=ADDRESS,
        source_version=hashlib.sha256(listing).hexdigest(), primary_file='latest.pdf',
        primary_version=hashlib.sha256(pdf).hexdigest(), project_id='Project', target_relative_path='articles/' + ARTICLE)
    calls = []
    def content(address, *, actor, max_bytes):
        calls.append(address)
        assert actor == ACTOR and max_bytes == preview.SOURCE_BUDGET
        if address == ADDRESS:
            return listing, 'application/vnd.tfi.directory+json', {'target_kind': 'directory'}
        return pdf, 'application/pdf', {'target_kind': 'file'}
    service = SimpleNamespace(
        parse_address=lambda address: SimpleNamespace(root_id=address.split('/')[0], suffix=tuple(address.split('/')[1:])),
        read_content=content,
        get=lambda identifier, **kw: {'resource_type': 'project', 'attributes': {'path': str(project), 'status': 'active'}})
    receipt = SimpleNamespace(get=lambda _id: None)
    return SimpleNamespace(args=arguments, service=service, receipt=receipt, queue=queue, registry=registry,
                           project=project, permissions=permissions, page=page, calls=calls)
