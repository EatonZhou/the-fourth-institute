"""Shared test fixtures for telepus notifications."""

from copy import deepcopy
from types import SimpleNamespace
import pytest
from management_portal.features.telepus.weixin_store import chat_key
from tests.support.telepus_weixin_test_support import bridge, incoming
from tests.support.telepus_bridge_support import ACTOR, FACADE, MEMBER


def mention(message):
    return dict(kind='chatroom', chatroom_id='chatroom_aaaaaaaaaaaa', title='开发群',
                url='/chatroom?id=chatroom_aaaaaaaaaaaa', unread_mentions=[{'message_id': message, 'ordinal': 17}],
                text='PRIVATE MESSAGE CONTENT')


def question(message):
    return dict(key='opaque-not-an-identity', source_resident_id=MEMBER, source_message_id=message,
                resident_id=FACADE, message_id='projected-' + message, title='助手',
                kind='question_set', url='/lineage?resident=' + FACADE)


@pytest.fixture
def reminder(bridge, monkeypatch):
    adapter, server, portal, binding = bridge
    incoming(adapter, server, '/help')
    server.sent.clear()
    adapter.store.budget(chat_key('bot'), reset=True)
    now = [1000.0]
    mailbox = {'items': [], 'pending_requests': []}
    watch = {'keys': ['arbitrary-conversation'], 'cursor': 'cursor', 'snapshot_required': False}
    failures = [False]
    calls = []

    def call(actor, instruction, arguments):
        if instruction == 'GetMessage':
            assert actor == ACTOR
            assert arguments['resident_id'] == FACADE
            assert any(q['message_id'] == arguments['message_id'] for q in mailbox['pending_requests'])
            return {'message': {'role': 'agent', 'content_parts': [{'type': 'async_questions',
                'questions': [{'title': '请选择检查范围', 'options': ['定向', '全部']}]}]}}
        if instruction == 'ListChatroomMessages':
            assert actor == ACTOR
            return {'messages': [dict(message_id=m['message_id'], author_id='alice',
                content_parts=[{'type': 'text', 'text': '请查看 ' + m['message_id']}])
                for item in mailbox['items'] for m in item.get('unread_mentions', [])]}
        assert actor == ACTOR and arguments == {'user_id': ACTOR}
        assert instruction == 'GetMailbox'
        calls.append(instruction)
        if failures[0]:
            raise PermissionError('PRIVATE TOKEN MUST NOT BE LOGGED')
        return deepcopy(mailbox)

    def first(actor, instruction, arguments):
        assert actor == ACTOR and instruction == 'WatchMailbox'
        assert arguments['user_id'] == ACTOR and 'after_cursor' in arguments
        calls.append(instruction)
        return [deepcopy(watch)]

    portal.call, portal.first_batch = call, first
    adapter.notifications.clock = lambda: now[0]
    return SimpleNamespace(adapter=adapter, server=server, portal=portal, binding=binding, now=now,
        box=mailbox, watch=watch, failed=failures, calls=calls, notices=adapter.notifications)


def enable(r, **changes):
    with r.adapter.store.lock(ACTOR):
        r.notices.update(ACTOR, **changes)
    r.notices.scan(ACTOR)


def due(r, *, flush=True):
    r.notices.scan(ACTOR)
    if flush:
        with r.adapter.store.lock(ACTOR):
            r.adapter.flush(ACTOR)


def scan_or_retry(r):
    from management_portal.features.telepus import notification_retry
    from management_common.tasks import store as tasks
    from tests.support.telepus_bridge_support import claim_and_run
    with r.notices.router.transaction() as c:
        job = notification_retry.active(c.raw, ACTOR)
        if job:
            tasks.record(c.raw, notification_retry.KIND, job["task_id"], values={"next_attempt_at": tasks.NOW})
    if not job:
        return r.notices.scan(ACTOR)
    delays = []
    def run(attempt):
        delay = r.notices.scan(ACTOR, retry_id=attempt["task_id"])
        delays.append(delay)
        return delay
    claim_and_run(notification_retry.KIND, job["task_id"], run)
    return delays[0]
