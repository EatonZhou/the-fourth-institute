"""Run accepted phone sends through the same Web worker that recovers them."""
from datetime import datetime, timedelta, timezone

import pytest

from management_common.tasks import store as tasks
from management_portal.features.telepus import outbound_tasks, weixin_adapter
from management_common.tasks.runtime import Scanner
from tests.support.telepus_bridge_support import ACTOR, FACADE, telepus_schema  # noqa: F401
from tests.support.telepus_bridge_test_support import chat  # noqa: F401
from tests.support.telepus_weixin_test_support import bridge, incoming  # noqa: F401


def test_weixin_owner_orders_recovers_and_expires(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    request = portal.delivered[-1][2]['message_id']
    portal.answer(FACADE, request, 'out', 'only the recipient should see this')
    monkeypatch.setattr(adapter, '_schedule', lambda task_id: None)
    adapter.refresh(ACTOR)
    chat = 'weixin:bot'
    first, = adapter.store.pending(chat)
    second = adapter.store.enqueue(chat, {'text':'second'})
    assert first['item']['link']['message_id'] == 'out' and 'text' not in first['item']
    monkeypatch.setattr(weixin_adapter, 'WeixinAdapter', lambda: adapter)
    scanner = Scanner({outbound_tasks.WEIXIN: (weixin_adapter.deliver, weixin_adapter.expire)}, owner_service="Web")
    with tasks.database().transaction() as conn:
        def claim(key, service):
            return tasks.claim_one(conn, 'test-web', outbound_tasks.WEIXIN, key,
                                   owner_service=service, lease_seconds=30)
        assert claim(first['id'], 'SocietyService') is None and claim(second, 'Web') is None
        job = claim(first['id'], 'Web')
    scanner._work(job)
    # A delayed callback from an earlier worker cannot send or acknowledge twice.
    scanner._work(job)
    assert [row['item_list'][0]['text_item']['text'] for row in server.sent] == ['only the recipient should see this']
    with tasks.database().transaction() as conn:
        job = claim(second, 'Web')
    adapter.store.update(ACTOR, context_token='')
    scanner._work(job)
    with tasks.database().transaction() as conn:
        waiting = tasks.read_task(conn, outbound_tasks.WEIXIN, second)
        assert waiting['state'] == 'queued' and waiting['last_error'] == 'Waiting for a Weixin message'
        assert waiting['next_attempt_at'] > datetime.now(timezone.utc) + timedelta(hours=1)
        conn.execute("UPDATE tasks SET next_attempt_at=now(), deadline_at=now() WHERE kind=%s AND task_id=%s",
                     (outbound_tasks.WEIXIN, second))
        job = tasks.claim_one(conn,'expiry',outbound_tasks.WEIXIN,second,owner_service='Web',lease_seconds=30,expired=True)
    scanner._work(job)
    with tasks.database().read() as conn:
        expired = tasks.read_task(conn,outbound_tasks.WEIXIN,second)
        assert expired['state'] == 'failed' and 'Weixin message' in expired['last_error']


def test_replayed_inbound_after_admission_has_one_local_reply(bridge, monkeypatch):
    adapter, server, _, _ = bridge
    # Simulate process loss between durable acceptance and the post-commit wake.
    with monkeypatch.context() as m:
        def crash(actor, **kwargs):
            raise SystemExit
        m.setattr(adapter, 'flush', crash)
        with pytest.raises(SystemExit):
            incoming(adapter, server, '/where', message_id=5)
    chat = 'weixin:bot'
    first, = adapter.store.pending(chat)
    incoming(adapter, server, '/where', message_id=5)
    assert [row['id'] for row in adapter.store.pending(chat)] == [first['id']]
    adapter.flush(ACTOR)
    assert len(server.sent) == 1


def test_telegram_worker_recovers_reference_only_reply(chat, monkeypatch):
    from management_portal.features.telepus import router_core, telegram_client, telegram_outbox
    chat.send('hello')
    chat.portal.answer(FACADE, chat.portal.delivered[-1][2]['message_id'], 'out','reply body')
    key, = telegram_outbox.collect(chat.core, chat.store.get_chat_state('c1'), force=True)
    sent = []
    class Telegram:
        def send_message(self, **kwargs):
            sent.append(kwargs['text'])
            return {'result': {'message_id': 821}}
    monkeypatch.setattr(router_core, 'RouterCore', lambda: chat.core)
    monkeypatch.setattr(telegram_client, 'TelegramClient', Telegram)
    handlers = {}
    monkeypatch.setattr(telegram_outbox.task_runtime, 'register',
                        lambda kind, run, expiry: handlers.update({kind:(run, expiry)}))
    telegram_outbox.register_handlers()
    scanner = Scanner(handlers, owner_service="Web")
    with tasks.database().transaction() as conn:
        job = tasks.claim_one(conn,'web',telegram_outbox.KIND,key,owner_service='Web',lease_seconds=30)
    scanner._work(job)
    scanner._work(job)
    assert sent == ['reply body'] and chat.store.linked_message('c1',821)['message_id'] == 'out'
