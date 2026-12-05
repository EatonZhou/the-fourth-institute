"""Shared test fixtures for article restore commit."""

from copy import deepcopy
from types import SimpleNamespace
import hashlib
import json
from management_common.state import deletions
import pytest
from management_portal.features.article import restore_commit as restore
from management_portal.features.article import restore_decision as decision
from management_portal.features.article import restore_source as source
from management_portal.resources.registry_store import get_registry_store
from management_common.directory.cleanup_store import DirectoryCleanupStore
from management_common.tasks import store as tasks
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.article_restore_evidence_test_support import ARTICLE, RESIDENT, ACTOR, SELECTOR, history_page


SOURCE = 'workspace_444444444444'


USER = 'recovery-owner'


@pytest.fixture
def world(tmp_path, permissions, monkeypatch):
    from management_portal.society_service.resident import deleted_history as resident_deleted_history, protocol as resident_protocol
    project = tmp_path / 'project'
    project.mkdir()
    permissions.users(USER)
    permissions.place(Fact('project', 'Project'), Fact('resident', RESIDENT), Fact('resident', ACTOR),
                      Fact('article', ARTICLE, {'project': 'Project'}), Fact('workspace', SOURCE))
    for principal in (ACTOR, USER):
        for rid, level in ((RESIDENT, '@admin'), (SOURCE, '@viewer'), ('Project', '@admin')):
            permissions.grant(principal, rid, level)
    permissions.grant('@principals', '@shared', '@viewer')
    registry = get_registry_store()
    with registry.database.transaction() as conn:
        deletions.record(conn, 'article', ARTICLE, cause='old-delete', deleted_by=ACTOR)
    old = tmp_path / 'deleted-paper'
    queue = DirectoryCleanupStore()
    with queue.database.transaction() as conn:
        deletions.enqueue_cleanup(conn, 'ResourceService', 'old-delete',
                                  objects=[{'kind': 'article', 'resource_id': ARTICLE}], actor=ACTOR, subject=ARTICLE)
        job = tasks.claim_one(conn, 'test-worker', 'deletion-cleanup.resource', 'old-delete',
                              owner_service='ResourceService', lease_seconds=60)
        assert job and tasks.finish(conn, job)
        cleanup_id = queue.enqueue(old, owner_id=ARTICLE, operation_id='old-delete', actor=ACTOR, connection=conn)
        conn.execute(f"""UPDATE {queue.tasks} SET state='succeeded',ended_at=clock_timestamp() WHERE task_id IN (SELECT cleanup_id FROM {queue.rows}) AND task_id=%s""", (cleanup_id,))
    page = history_page()
    item = page['items'][0]
    call = json.loads(item['input_text'])
    call['arguments']['arguments']['fields']['path'] = str(old)
    item['input_text'] = json.dumps(call)
    wrapper = json.loads(item['output_text'])
    receipt = json.loads(wrapper['output'][0]['text'])
    receipt['result']['resource']['canonical_root'] = str(old)
    wrapper['output'][0]['text'] = json.dumps(receipt)
    item['output_text'] = json.dumps(wrapper)
    monkeypatch.setattr(resident_deleted_history, 'read_history', lambda *a, **kw: deepcopy(page))
    files = {'main.md': '# Original\n部分恢复；删除前最终版本未找齐。\n'.encode(),
             'old.pdf': b'%PDF-1.7 old draft', 'old-source/main.tex': b'old source'}
    address = SOURCE + '/file/candidate'
    def content(location, *, actor, max_bytes):
        assert actor == ACTOR
        relative = location.removeprefix(address).lstrip('/')
        if relative in files:
            return files[relative], 'application/octet-stream', {'target_kind': 'file'}
        prefix = relative + '/' if relative else ''
        names = {}
        for path in files:
            if path.startswith(prefix):
                rest = path[len(prefix):]
                name = rest.split('/')[0]
                names[name] = 'directory' if '/' in rest else 'text'
        data = json.dumps({'entries': [{'name': n, 'kind': k} for n,k in names.items()],
                           'truncated': False, 'hidden_count': 0}).encode()
        return data, 'application/vnd.tfi.directory+json', {'target_kind': 'directory'}
    service = SimpleNamespace(read_content=content,
        parse_address=lambda a: SimpleNamespace(root_id=a.split('/')[0], suffix=tuple(a.split('/')[1:])),
        get=lambda _id, **kw: {'resource_type': 'project', 'attributes': {'path': str(project), 'status': 'active'}})
    description, _ = source.snapshot(service, address, ACTOR)
    args = dict(article_id=ARTICLE, **SELECTOR, source_address=address, source_version=description['version'],
        primary_file='main.md', primary_version=hashlib.sha256(files['main.md']).hexdigest(),
        project_id='Project', target_relative_path='articles/' + ARTICLE,
        decision_resident_id=ACTOR, proposal_message_id='msg_1111', decision_message_id='msg_2222',
        inheritance_digest='0' * 64)
    args['inheritance_digest'] = restore.current_sharing(ACTOR, args)['digest']
    tool = restore.read_tool_registration(article_id=ARTICLE, actor=ACTOR, **SELECTOR)
    scope = restore.scope_for(args, tool, restore.current_sharing(ACTOR, args))
    proposal = {'content_parts': [{'type': 'text', 'text': decision.proposal_text(scope)},
        {'type': 'async_questions', 'answer_message_id': 'msg_2222',
         'questions': [{'title': '同意上述具体共享范围？', 'options': [decision.APPROVE, '不同意']}]}]}
    answer = {'role': 'user', 'author_id': USER, 'origin': {'sender': {'kind': 'user', 'id': USER}},
        'content_parts': [{'type': 'async_question_answer', 'source_message_id': 'msg_1111',
                          'answers': [{'question_index': 0, 'answer': decision.APPROVE}]}]}
    messages = {'msg_1111': proposal, 'msg_2222': answer}
    monkeypatch.setattr(resident_protocol, 'get_resident_message', lambda r,a,m: deepcopy(messages[m]))
    return SimpleNamespace(args=args, service=service, receipt=SimpleNamespace(get=lambda _: None),
        queue=queue, registry=registry, files=files, permissions=permissions, project=project,
        destination=project / 'articles' / ARTICLE, old=old, page=page, messages=messages, scope=scope)


def apply(world, **changes):
    return restore.restore(arguments=world.args | changes, actor=ACTOR, service=world.service,
                           receipt_store=world.receipt, operation_id='recovery-1')
