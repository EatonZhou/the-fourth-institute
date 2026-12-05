"""Mailbox/iLink simulation; no real accounts, chatrooms or Weixin sends.

:module: workbench.notifications
"""

from tests.support.telepus_weixin_test_support import bridge  # noqa: F401 - fixture dependencies
from tests.support.telepus_notifications_test_support import due, enable, mention, question, reminder
from types import SimpleNamespace

from management_portal.features.telepus.outbound_tasks import table as task_table
import pytest

from management_portal.features.telepus.notifications import Notifications, settings
from management_portal.features.telepus.router_store import RouterStore
from management_portal.features.telepus.weixin_store import chat_key
from tests.support.telepus_weixin_test_support import incoming, ACCOUNT
from tests.support.telepus_bridge_support import ACTOR, FACADE, MEMBER, telepus_schema  # noqa: F401
from tests.support.permission_test_support import permissions  # noqa: F401












def test_defaults_command_and_self_admin_permissions(reminder, monkeypatch):
    r = reminder
    assert r.notices.preferences(ACTOR) == {'mention': False, 'question': False}
    from management_portal.features.telepus import portal_client, weixin_binding
    from management_portal.features.telepus import watchboard as telepus
    from management_portal import permission_system
    monkeypatch.setattr(weixin_binding, 'WeixinBinding', lambda: r.binding)
    def client(channel):
        assert channel == 'weixin'
        return r.portal
    monkeypatch.setattr(portal_client, 'PortalClient', client)
    monkeypatch.setattr(telepus, '_contact_user', lambda name, **kw: name)
    monkeypatch.setattr(permission_system, 'user_category', lambda actor: 'portal_admin' if actor == 'admin' else 'user')
    assert settings(ACTOR, changes={'mention': True})['mention']
    with pytest.raises(PermissionError):
        settings('bob', ACTOR, {'question': True})
    assert settings('admin', ACTOR, {'question': True}) == {'mention': True, 'question': 'each', 'lineage_failure': True}
    assert settings(ACTOR, changes={'mention': False, 'question': False}) == {'mention': False, 'question': 'off', 'lineage_failure': True}
    incoming(r.adapter, r.server, '/notify mention on', message_id=2)
    incoming(r.adapter, r.server, '/notify question on', message_id=3)
    assert r.notices.preferences(ACTOR) == {'mention': True, 'question': True}
    incoming(r.adapter, r.server, '/notify mention off', message_id=4)
    incoming(r.adapter, r.server, '/notify question off', message_id=5)
    assert not any(r.notices.preferences(ACTOR).values())
    assert not r.portal.delivered


@pytest.mark.parametrize('arrival', ['after_success', 'before_commit'])
def test_enable_captures_baseline_before_first_scan(reminder, monkeypatch, arrival):
    r = reminder
    r.box['items'] = [mention('old')]
    snapshot = r.notices.snapshot

    def snapshot_with_arrival(actor):
        current = snapshot(actor)
        r.box['items'].append(mention('new'))
        return current

    if arrival == 'before_commit':
        monkeypatch.setattr(r.notices, 'snapshot', snapshot_with_arrival)
    with r.adapter.store.lock(ACTOR):
        assert r.notices.update(ACTOR, mention=True)['mention']
    monkeypatch.setattr(r.notices, 'snapshot', snapshot)
    with r.notices.router.connect() as c:
        assert c.execute("SELECT baseline_ready FROM notification_preferences WHERE category='mention'").fetchone()[0]
        assert c.execute("SELECT status FROM notification_deliveries WHERE source_message_id='old'").fetchone()[0] == 'baseline'
    assert not r.notices.pending(ACTOR)
    if arrival == 'after_success':
        r.box['items'].append(mention('new'))
    r.notices.scan(ACTOR)
    assert [p['source_message_id'] for p in r.notices.pending(ACTOR)] == ['new']


@pytest.mark.parametrize('failure', ['permission', 'partial', 'baseline_write'])
def test_enable_failure_preserves_switches_and_baseline(reminder, monkeypatch, failure):
    r = reminder
    r.box['items'] = [mention('old')]
    enable(r, mention=True)
    if failure == 'permission':
        r.failed[0] = True
    elif failure == 'partial':
        r.box['incomplete'] = True
    else:
        def fail(*args):
            raise RuntimeError('baseline write failed')
        monkeypatch.setattr(r.notices, '_reconcile', fail)
    with r.adapter.store.lock(ACTOR), pytest.raises((PermissionError, ValueError, RuntimeError)):
        r.notices.update(ACTOR, mention=False, question=True)
    assert r.notices.preferences(ACTOR) == {'mention': True, 'question': False}
    with r.notices.router.connect() as c:
        assert c.execute("SELECT baseline_ready FROM notification_preferences WHERE category='mention'").fetchone()[0]
        assert c.execute("SELECT status FROM notification_deliveries WHERE source_message_id='old'").fetchone()[0] == 'baseline'


def test_baseline_once_restart_and_snapshot_required_offline_new(reminder):
    r = reminder
    r.box['items'] = [mention('old')]
    enable(r, mention=True)
    assert not r.notices.pending(ACTOR)
    r.box['items'].append(mention('new'))
    due(r)
    assert len(r.server.sent) == 1
    restarted = Notifications(RouterStore(r.adapter.router.store.schema), r.portal, clock=lambda: r.now[0])
    r.watch.update(snapshot_required=True, keys=[])
    r.box['items'].append(mention('offline'))
    restarted.scan(ACTOR)
    assert [p['source_message_id'] for p in restarted.pending(ACTOR)] == ['offline']
    r.adapter.notifications = r.notices = restarted
    due(r)
    assert len(r.server.sent) == 2
    due(r)
    assert len(r.server.sent) == 2


def test_missing_question_field_delays_baseline_and_never_clears_pending(reminder):
    r = reminder
    del r.box['pending_requests']
    enable(r, question=True)
    with r.notices.router.connect() as c:
        assert not c.execute('SELECT baseline_ready FROM notification_preferences WHERE category=\'question\'').fetchone()[0]
    r.box['pending_requests'] = [question('old')]
    r.notices.scan(ACTOR)
    assert not r.notices.pending(ACTOR)
    r.box['pending_requests'].append(question('new'))
    due(r, flush=False)
    del r.box['pending_requests']
    r.adapter.flush(ACTOR)
    assert not r.server.sent and len(r.notices.pending(ACTOR)) == 1
    assert r.adapter.store.pending(chat_key('bot'))
    r.box['pending_requests'] = [question('new')]
    from tests.support.telepus_bridge_support import make_weixin_retry_due
    make_weixin_retry_due(r.adapter.router.store, ACTOR)
    r.adapter.flush(ACTOR)
    assert len(r.server.sent) == 1


@pytest.mark.parametrize('failure', ['permission', 'partial', 'off', 'read'])
def test_revalidate_before_send_and_do_not_mutate_on_failed_read(reminder, failure, capsys):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    if failure == 'permission':
        r.failed[0] = True
    elif failure == 'partial':
        r.box['next_cursor'] = 'unread-page'
    elif failure == 'off':
        r.notices.update(ACTOR, mention=False)
    else:
        r.box['items'] = []
    r.adapter.flush(ACTOR)
    assert not r.server.sent
    assert len(r.notices.pending(ACTOR)) == (1 if failure in ('permission', 'partial') else 0)
    assert 'PRIVATE' not in str(capsys.readouterr())
    assert not any(name.startswith(('Mark', 'Answer')) for name in r.calls)


def test_immediate_pending_batch_five_items_one_message(reminder):
    r = reminder
    enable(r, mention=True, question=True)
    r.box['items'] = [mention(str(i)) for i in range(7)]
    r.box['pending_requests'] = [question('q')]
    r.notices.scan(ACTOR)
    r.adapter.flush(ACTOR)
    text = r.server.sent[0]['item_list'][0]['text_item']['text']
    assert '8 件事' in text and '另有 3 项' in text
    assert 'http' not in text
    assert text.count('alice') == 5 and text.count('开发群') == 5 and '请查看' in text
    assert 'PRIVATE' not in text and len(r.notices.pending(ACTOR)) == 3
    assert r.adapter.store.pending(chat_key('bot'))
    r.adapter.flush(ACTOR)
    assert len(r.server.sent) == 4 and not r.notices.pending(ACTOR)
    second = '\n'.join(m['item_list'][0]['text_item']['text'] for m in r.server.sent[1:])
    assert '引用这条消息回答' in second


def texts(r):
    return [m['item_list'][0]['text_item']['text'] for m in r.server.sent]


def spend(r, n):
    for _ in range(n):
        r.adapter.store.budget(chat_key('bot'), spent=True)


def test_last_slot_sends_one_pause_notice_then_resumes_after_inbound(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('kept'), mention('read-later')]
    due(r, flush=False)
    spend(r, r.adapter.budget - 1)
    for _ in range(3):
        r.adapter.flush(ACTOR)
        r.notices.scan(ACTOR)
    assert texts(r) == [r.adapter.PAUSE_NOTICE]
    assert r.adapter.store.budget(chat_key('bot')) == (r.adapter.budget, False)
    assert len(r.notices.pending(ACTOR)) == 2 and r.adapter.store.pending(chat_key('bot'))
    # One reminder became invalid while paused; only the valid one is sent.
    r.box['items'] = [mention('kept')]
    r.server.sent.clear()
    incoming(r.adapter, r.server, '/where', message_id=2)
    sent = texts(r)
    assert len(sent) == 2 and 'kept' in sent[1] and 'read-later' not in sent[1]
    assert r.adapter.PAUSE_NOTICE not in sent and not r.notices.pending(ACTOR)


def test_pause_resumes_with_summary_when_too_many(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention(str(i)) for i in range(5)]
    due(r, flush=False)
    spend(r, r.adapter.budget - 1)
    r.adapter.flush(ACTOR)
    assert texts(r) == [r.adapter.PAUSE_NOTICE]
    r.server.sent.clear()
    incoming(r.adapter, r.server, '/where', message_id=2)
    assert '5 件事' in texts(r)[1] and not r.notices.pending(ACTOR)


def test_reply_notice_already_used_last_slot_suppresses_pause(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    spend(r, r.adapter.budget - 1)
    r.adapter.enqueue(chat_key('bot'), [{'text': '回复一'}, {'text': '回复二'}])
    r.adapter.flush(ACTOR)
    r.adapter.flush(ACTOR)
    assert texts(r) == ['还有 2 条回复，回复任意消息继续接收']
    assert len(r.notices.pending(ACTOR)) == 1


def test_pause_notice_minus_two_blocks_without_retry(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    spend(r, r.adapter.budget - 1)
    r.server.reject = -2
    r.adapter.flush(ACTOR)
    assert r.adapter.store.budget(chat_key('bot'))[1] is True
    r.server.reject = 0
    r.adapter.flush(ACTOR)
    assert not r.server.sent and len(r.notices.pending(ACTOR)) == 1


def test_pause_notice_skipped_when_no_reminder_is_still_valid(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    spend(r, r.adapter.budget - 1)
    r.box['items'] = []
    r.adapter.flush(ACTOR)
    assert not r.server.sent and not r.adapter.store.pending(chat_key('bot'))
    assert r.adapter.store.budget(chat_key('bot')) == (r.adapter.budget - 1, False)


@pytest.mark.parametrize('gate', ['exhausted', 'no_context', 'minus_two'])
def test_budget_wait_and_next_inbound_send_reply_before_summary(reminder, gate):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    if gate == 'exhausted':
        spend(r, r.adapter.budget)
    elif gate == 'no_context':
        r.adapter.store.update(ACTOR, context_token='')
    else:
        r.server.reject = -2
    r.adapter.flush(ACTOR)
    assert not r.server.sent and len(r.notices.pending(ACTOR)) == 1
    r.server.reject = 0
    incoming(r.adapter, r.server, '/where', message_id=2)
    texts = [m['item_list'][0]['text_item']['text'] for m in r.server.sent]
    assert len(texts) == 2 and '**alice** 在 **开发群** 里 @了你' in texts[1]
    assert not r.notices.pending(ACTOR)


def test_card_confirmed_source_dedup_projection_and_reminder_does_not_block_card(reminder):
    r = reminder
    enable(r, question=True)
    r.box['pending_requests'] = [question('source-q')]
    due(r, flush=False)
    state = r.adapter.router.store.get_chat_state(chat_key('bot'))
    message = {'message_id': 'projected-q', 'family_reply': {'resident_id': MEMBER, 'message_id': 'source-q'}}
    part = {'answer_message_id': 'answer-q', 'questions': [{'title': 'Approve?', 'options': ['yes', 'no']}]}
    outgoing = r.adapter.router._open_questions(state, FACADE, message, part, member_owned=True)
    r.adapter.enqueue(chat_key('bot'), outgoing)
    r.adapter.flush(ACTOR)
    assert len(r.server.sent) == 1 and '问题 1/1' in r.server.sent[0]['item_list'][0]['text_item']['text']
    assert not r.notices.pending(ACTOR)
    r.box['pending_requests'].append(question('source-q2'))
    due(r)
    assert len(r.server.sent) == 2
    message['message_id'] = 'projection-q2'
    message['family_reply']['message_id'] = 'source-q2'
    part['answer_message_id'] = 'answer-q2'
    r.adapter.enqueue(chat_key('bot'), r.adapter.router._open_questions(state, FACADE, message, part, member_owned=True))
    r.adapter.flush(ACTOR)
    assert len(r.server.sent) == 3


def test_reenable_builds_new_baseline_unbind_clears_and_expiry_stops(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    r.notices.update(ACTOR, mention=False)
    enable(r, mention=True)
    r.adapter.flush(ACTOR)
    assert not r.server.sent
    r.binding.unbind(ACTOR)
    assert r.notices.preferences(ACTOR) == {'mention': False, 'question': False}
    assert not r.adapter.store.pending(chat_key('bot'))
    r.adapter.store.save_account(ACTOR, ACCOUNT)
    assert not any(r.notices.preferences(ACTOR).values())


def test_question_resident_title(reminder):
    r = reminder
    enable(r, question=True)
    q = question('name')
    q.pop('title')
    r.box['pending_requests'] = [q]
    due(r)
    assert '个人助手' in r.server.sent[0]['item_list'][0]['text_item']['text']


def test_network_retry_backoff_and_expired_binding_stops_listening(reminder):
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention('new')]
    due(r, flush=False)
    r.server.reject = 500
    r.adapter.flush(ACTOR)
    assert not r.server.sent
    calls = len(r.calls)
    r.adapter.flush(ACTOR)
    assert len(r.calls) == calls
    with r.notices.router.connect() as c:
        c.execute(f"UPDATE {task_table()} SET next_attempt_at=now() WHERE kind='telepus-weixin-send' AND actor=?", (ACTOR,))
    r.server.reject = -14
    r.adapter.flush(ACTOR)
    assert r.adapter.store.account(ACTOR)['status'] == 'expired'
    assert not any(r.notices.preferences(ACTOR).values())
    calls = len(r.calls)
    r.notices.scan(ACTOR)
    assert len(r.calls) == calls


def test_new_question_field_is_discovered_on_durable_question_change(reminder):
    r = reminder
    del r.box['pending_requests']
    enable(r, question=True)
    r.watch['keys'] = ['resident:question-source']
    r.box['pending_requests'] = [question('existing')]
    r.now[0] += 31
    r.notices.scan(ACTOR)
    assert not r.notices.pending(ACTOR)
    with r.notices.router.connect() as c:
        assert c.execute("SELECT baseline_ready FROM notification_preferences WHERE category='question'").fetchone()[0]


def test_real_kernel_default_account_self_mailbox_permissions(permissions, monkeypatch):
    """Real declarations, default PAR rows and kernel checks; only mailbox data is synthetic."""
    from management_portal.web import web_isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
    from management_portal.hatg.kernel import InstructionKernel

    permissions.users('notify_alice', 'notify_bob')
    reads = []
    monkeypatch.setattr(web_isa, '_inbox_entries', lambda actor, *_: reads.append(actor) or [])
    from management_portal import society_service
    monkeypatch.setattr(society_service, 'get_society_service', lambda: SimpleNamespace(
        resident=SimpleNamespace(list_user_pending_requests=lambda actor: {'requests': []})))
    kernel = InstructionKernel(web_isa.binding(), store=None)
    for actor, other in [('notify_alice', 'notify_bob'), ('notify_bob', 'notify_alice')]:
        context = InstructionContext(caller=actor, entry='web', channel='weixin')
        own = kernel.execute(InstructionCall.from_payload({'instruction': 'GetMailbox', 'arguments': {'user_id': actor}}), context)
        assert own.status == 'committed', own.error
        assert own.result['items'] == []
        refused = kernel.execute(InstructionCall.from_payload({'instruction': 'GetMailbox', 'arguments': {'user_id': other}}), context)
        assert refused.error['code'] in ('instruction.forbidden', 'instruction.not_found')
        stream = kernel.stream(InstructionCall.from_payload({'instruction': 'WatchMailbox',
            'arguments': {'user_id': actor, 'timeout_seconds': 1}}), context)
        try:
            assert next(stream)[0]['snapshot_required']
        finally:
            stream.close()
        with pytest.raises(InstructionError) as denied:
            next(kernel.stream(InstructionCall.from_payload({'instruction': 'WatchMailbox',
                'arguments': {'user_id': other, 'timeout_seconds': 1}}), context))
        assert denied.value.code in ('instruction.forbidden', 'instruction.not_found')
    assert reads == ['notify_alice', 'notify_bob']


def test_uncertain_summary_is_not_replayed_under_a_new_group_identity(reminder):
    from tests.support.telepus_bridge_support import make_weixin_retry_due
    r = reminder
    enable(r, mention=True)
    r.box['items'] = [mention(str(i)) for i in range(4)]
    factory = r.adapter.client_factory

    def ambiguous(account):
        client = factory(account)
        send = client.send
        def lose_receipt(*args, **kwargs):
            send(*args, **kwargs)
            raise TimeoutError
        client.send = lose_receipt
        return client

    r.adapter.client_factory = ambiguous
    due(r)
    assert len(r.server.sent) == 1
    r.adapter.client_factory = factory
    r.box['items'].append(mention('new'))
    due(r, flush=False)
    make_weixin_retry_due(r.adapter.router.store, ACTOR)
    r.adapter.flush(ACTOR)
    assert len(r.server.sent) == 1
    assert [record['source_message_id'] for record in r.notices.pending(ACTOR)] == ['new']
    due(r)
    assert len(r.server.sent) == 2 and 'new' in texts(r)[-1]
