"""Check TAU fixture eligibility on disposable conversations with the real ISA readers.

:module: platform.core
"""

import pytest

from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
from management_portal.features.test_framework.compatibility import test_actor as configured_actor
from management_portal.features.test_framework.tau_history_fixture import disposable_history, older_exchange
from management_portal.society_service.resident import conversation_stream
from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import lineage, resident  # noqa: F401
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401


def _append(repo, rid, mid, role, text, reply_to=None):
    item = {'message_id': mid, 'role': role, 'content_parts': [{'type': 'text', 'text': text}]}
    if reply_to:
        item['reply_to_message_id'] = reply_to
    repo.append_message(rid, item)


def test_older_pair_requires_native_window_and_final_reply(lineage):
    """原生首屏外的输入与正式最终回复才是可分页的成对样本。"""
    rid = resident(lineage, 'History')
    repo = conversation_stream.get_repository()
    _append(repo, rid, 'msg_question', 'user', 'Review the work order')
    _append(repo, rid, 'msg_progress', 'agent', 'Work in progress', 'msg_question')
    _append(repo, rid, 'msg_answer', 'agent', 'Work order reviewed', 'msg_question')
    repo.set_input_state(rid, 'msg_question', 'completed')
    args = {'resident_id': rid, 'history_limit': 50}
    pair = dict(input_id='msg_question', reply_id='msg_answer', query='work order')
    current = ok('GetConversation', args)
    assert older_exchange(ok, rid, current, **pair)['reason'] == 'exchange_on_first_page'
    for i in range(50):
        _append(repo, rid, f'msg_later_{i}', 'user', f'Later item {i}')
    first = ok('GetConversation', args)
    proof = older_exchange(ok, rid, first, **pair)
    assert proof == {'ready': True, 'resident_id': rid, 'input_id': 'msg_question',
                     'reply_id': 'msg_answer', 'first_next_cursor': first['next_cursor']}
    bad = dict(pair, reply_id='msg_progress')
    assert older_exchange(ok, rid, first, **bad)['reason'] == 'content_or_reply_mismatch'


def test_disposable_message_requires_current_case_allocation(lineage, tmp_path):
    """只有本例分配的成员可进入消息读取；空历史可恢复为同一成员的已存消息。"""
    store = LifecycleStore()
    scope = store.open(str(tmp_path.resolve()), actor=configured_actor(),
                       run_id='fixture-test', case_id='test_d4a347ab577e')
    outside = resident(lineage, 'Outside')
    with lifecycle_scope(scope, actor=configured_actor()):
        rid = resident(lineage, 'Disposable')
    assert rid in store.pending(scope)
    with pytest.raises(ValueError, match='pending Resident'):
        disposable_history(tmp_path, outside, lambda *_: pytest.fail('read outside scope'), run_id='fixture-test')
    assert disposable_history(tmp_path, rid, ok, run_id='fixture-test')['reason'] == 'no_readable_message'
    repo = conversation_stream.get_repository()
    _append(repo, rid, 'msg_original', 'user', 'An existing disposable note')
    assert disposable_history(tmp_path, rid, ok, run_id='fixture-test') == {
        'ready': True, 'scope_id': scope, 'resident_id': rid, 'message_id': 'msg_original'}
    _append(repo, rid, 'msg_reply', 'agent', 'An existing reply', 'msg_original')
    assert disposable_history(tmp_path, rid, ok, run_id='fixture-test')['message_id'] == 'msg_reply'
    with pytest.raises(ValueError, match='pending Resident'):
        disposable_history(tmp_path, rid, lambda *_: pytest.fail('read another Run'), run_id='another-run')
    repo.append_message(rid, {'message_id': 'msg_attachment', 'role': 'user', 'content_parts': [
        {'type': 'file', 'path': 'fixture-note.txt'}]})
    assert disposable_history(tmp_path, rid, ok, run_id='fixture-test')['message_id'] == 'msg_attachment'
