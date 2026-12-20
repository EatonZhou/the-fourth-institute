"""Simulated iLink server, persistence and channel regressions.

:module: platform.core
"""
from tests.support.telepus_weixin_test_support import ACCOUNT, ILinkServer, bridge as bridge, incoming
import json
from urllib.parse import parse_qs
import pytest
from management_portal.features.telepus.router_core import RouterCore
from management_portal.features.telepus.router_store import RouterStore
from management_portal.features.telepus.weixin_adapter import WeixinAdapter
from management_portal.features.telepus.weixin_binding import WeixinBinding
from management_portal.features.telepus.weixin_client import WeixinClient, WeixinError, crypt
from management_portal.features.telepus.weixin_store import chat_key
from tests.support.telepus_bridge_support import ACTOR, FACADE, FakePortal, telepus_schema  # noqa: F401





@pytest.fixture
def service_runtime(monkeypatch):
    from management_portal.features.telepus.runtime import TelepusRuntime
    from types import SimpleNamespace
    runtime = SimpleNamespace(ready=True, calls=0)
    def ensure(_self):
        from management_common.operation.errors import OperationError
        runtime.calls += 1
        if not runtime.ready:
            raise OperationError('service failed', code='telepus.service_control_failed', http_status=503)
        return {'complete': True}
    monkeypatch.setattr(TelepusRuntime, 'ensure_weixin', ensure)
    monkeypatch.setattr(TelepusRuntime, 'status', lambda *args: {'complete': runtime.ready})
    return runtime


@pytest.fixture(autouse=True)
def isolated_binding_services(service_runtime):
    pass






def test_binding_pin_redirect_expiry_and_private_result(bridge):
    adapter, server, _, binding = bridge
    binding.unbind(ACTOR)
    first = binding.start(ACTOR)
    assert 'test-private' not in json.dumps(first)
    session = first['session_id']
    assert binding.get('bob', session)['status'] == 'expired'
    server.statuses = [dict(status='need_verifycode'), dict(status='scaned_but_redirect', redirect_host='alt.weixin.qq.com'),
                       dict(status='scaned'), dict(status='expired'), dict(status='confirmed', **ACCOUNT)]
    assert binding.get(ACTOR, session)['status'] == 'need_verifycode'
    binding.get(ACTOR, session, '1234')
    assert parse_qs(server.requests[-1][0].query)['verify_code'] == ['1234']
    binding.get(ACTOR, session)
    assert server.requests[-1][0].hostname == 'alt.weixin.qq.com'
    assert 'verify_code' not in parse_qs(server.requests[-1][0].query)
    assert binding.get(ACTOR, session)['attempt'] == 2
    assert binding.get(ACTOR, session) == {'status': 'active'}
    assert adapter.store.binding(ACTOR, session) is None
    assert binding.unbind(ACTOR)['status'] == 'unbound'
    assert not adapter.store.account(ACTOR)


def test_existing_binding_starts_services_without_rebinding(bridge, service_runtime):
    adapter, server, _, binding = bridge
    previous = adapter.store.account(ACTOR)
    assert binding.start(ACTOR)['status'] == 'active'
    assert adapter.store.account(ACTOR) == previous
    assert not server.requests and service_runtime.calls == 1


def test_service_failure_before_qr_preserves_existing_binding(bridge, service_runtime):
    from management_common.operation.errors import OperationError
    adapter, server, _, binding = bridge
    previous = adapter.store.account(ACTOR)
    service_runtime.ready = False
    with pytest.raises(OperationError):
        binding.start(ACTOR)
    assert adapter.store.account(ACTOR) == previous
    assert not server.requests


def test_service_failure_after_confirmation_is_visible_and_keeps_binding(bridge, service_runtime):
    adapter, server, _, binding = bridge
    binding.unbind(ACTOR)
    session = binding.start(ACTOR)['session_id']
    service_runtime.ready = False
    server.statuses = [dict(status='confirmed', **ACCOUNT)]
    result = binding.get(ACTOR, session)
    assert result['status'] == 'active' and result['service_error']
    assert adapter.store.account(ACTOR)['status'] == 'active'
    assert binding.get(ACTOR)['service_error']
    calls = service_runtime.calls
    service_runtime.ready = True
    assert not binding.get(ACTOR).get('service_error')
    assert service_runtime.calls == calls  # A read never re-enables an explicitly stopped service.


def test_binding_stops_after_three_codes(bridge):
    _, server, _, binding = bridge
    binding.unbind(ACTOR)
    session = binding.start(ACTOR)['session_id']
    server.statuses = [dict(status='expired')] * 3
    binding.get(ACTOR, session)
    binding.get(ACTOR, session)
    assert binding.get(ACTOR, session) == {'status': 'expired'}


def test_two_users_bind_on_same_watchboard_and_reach_their_own_amas(telepus_schema, monkeypatch):
    """Two signed-in Users have separate QR sessions, bots, AMAs and revocation."""
    from types import SimpleNamespace
    from management_portal.features.telepus import weixin_binding
    from management_portal.features.telepus import watchboard as telepus
    from management_portal.permission_system.access import portal_access_control

    store = RouterStore(telepus_schema)
    store.init_schema()
    from management_portal import permission_system
    monkeypatch.setattr(permission_system, 'allows', lambda actor, name, args: actor == args.get('user_id', actor))
    actors = ('alice', 'bob')
    facades = dict(zip(actors, (FACADE, 'resident_bbbbbbbbbbbb')))
    accounts = {actor: {**ACCOUNT, 'portal_actor': actor, 'ilink_bot_id': f'bot-{actor}',
                       'ilink_user_id': f'scanner-{actor}'} for actor in actors}
    portals = {actor: FakePortal(actor, facades[actor]) for actor in actors}
    servers = {actor: ILinkServer() for actor in actors}
    login = ILinkServer()

    class UsersPortal:
        def __getattr__(self, method):
            return lambda actor, *args, **kwargs: getattr(portals[actor], method)(actor, *args, **kwargs)

    def factory(account=None):
        return WeixinClient(account, transport=servers[account['portal_actor']] if account else login)

    binding = WeixinBinding(store, factory)
    adapter = WeixinAdapter(RouterCore(store=store, portal=UsersPortal()), client_factory=factory)
    monkeypatch.setattr(weixin_binding, 'WeixinBinding', lambda: binding)
    monkeypatch.setattr(telepus, '_read_telepus_telegram_user_contacts', lambda: {})
    monkeypatch.setattr(portal_access_control, 'get_portal_access_store', lambda: SimpleNamespace(
        user=lambda name: {'username': name, 'configured': name in actors, 'status': 'active'}))
    contexts = {actor: SimpleNamespace(actor=actor, resident_id='resident_4d7f422f024f') for actor in actors}
    sessions = {actor: telepus.act(contexts[actor], 'weixin-start', {})['binding']['session_id'] for actor in actors}
    assert sessions['alice'] != sessions['bob']
    # A caller cannot confirm or replace someone else's QR session.
    assert telepus.act(contexts['bob'], 'weixin-get', {'session_id': sessions['alice']})['binding']['status'] == 'expired'
    with pytest.raises(PermissionError, match='PAR'):
        telepus.act(contexts['bob'], 'weixin-unbind', {'user_id': 'alice'})
    for actor in actors:
        login.statuses.append(dict(status='confirmed', **accounts[actor]))
        assert telepus.act(contexts[actor], 'weixin-get', {'session_id': sessions[actor]})['binding']['status'] == 'active'
        if actor == 'alice':
            other = telepus.project(contexts['bob'])
            rows = {row['portal_actor']: row for row in other['weixin_users']['users']}
            assert rows['bob']['status'] == 'unbound' and rows['bob']['can_manage']
            assert rows['alice']['status'] == 'active' and not rows['alice']['can_manage']
            assert other['telegram_users']['current_user'] == 'bob'
            assert other['telegram_users']['permissions']['can_manage']
    assert set(adapter.store.active_actors()) == set(actors)

    def receive(actor, message_id):
        servers[actor].messages = [dict(message_id=message_id, from_user_id=accounts[actor]['ilink_user_id'],
            message_type=1, context_token=f'context-{actor}',
            item_list=[{'type': 1, 'text_item': {'text': f'hello from {actor}'}}])]
        adapter.poll_once(actor)

    for actor in actors:
        receive(actor, 1)  # Same upstream ID in separate bots must not deduplicate.
        resident, _, message, _ = portals[actor].delivered[0]
        assert resident == facades[actor]
        assert message['content_parts'][0]['text'] == f'hello from {actor}'
        portals[actor].answer(resident, message['message_id'], f'reply-{actor}', f'answer for {actor}')
        adapter.refresh(actor)
        assert servers[actor].sent[-1]['to_user_id'] == accounts[actor]['ilink_user_id']
        assert f'answer for {actor}' in servers[actor].sent[-1]['item_list'][0]['text_item']['text']
        assert adapter.store.account(actor)['context_token'] == f'context-{actor}'
    assert portals['alice'].delivered[0][2]['message_id'] != portals['bob'].delivered[0][2]['message_id']
    assert telepus.act(contexts['alice'], 'weixin-unbind', {})['binding']['status'] == 'unbound'
    assert next(row for row in telepus.project(contexts['bob'])['weixin_users']['users']
                if row['portal_actor'] == 'bob')['status'] == 'active'
    receive('bob', 2)
    assert len(portals['bob'].delivered) == 2
    assert len(portals['alice'].delivered) == 1


def test_binding_quiet_long_poll_retries_before_web_deadline_and_recovers_confirmation(bridge):
    adapter, server, _, binding = bridge
    binding.unbind(ACTOR)
    session = binding.start(ACTOR)['session_id']
    attempts = []

    def transport(url, method, headers, body, timeout):
        attempts.append(timeout)
        if len(attempts) == 1:
            raise WeixinError('network', 'http')
        return server(url, method, headers, body, timeout)

    binding.client_factory = lambda account=None: WeixinClient(account, transport=transport)
    waiting = binding.get(ACTOR, session)
    assert waiting['status'] == 'wait' and waiting['retryable']
    assert waiting['session_id'] == session and attempts == [5]
    server.statuses = [dict(status='confirmed', **ACCOUNT)]
    assert binding.get(ACTOR, session) == {'status': 'active'}
    # The server committed, but the browser lost the confirmation response.
    assert binding.get(ACTOR, session)['status'] == 'active'
    incoming(adapter, server, '/help')
    assert any('/help' in msg['item_list'][0]['text_item']['text'] for msg in server.sent)


@pytest.mark.parametrize("replace", [False, True])
def test_pending_weixin_poll_does_not_block_session_revocation(bridge, replace):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from urllib.parse import urlsplit

    adapter, server, _, binding = bridge
    binding.unbind(ACTOR)
    old = binding.start(ACTOR)['session_id']
    entered = Event()
    release = Event()

    def transport(url, method, headers, body, timeout):
        if urlsplit(url).path.endswith('/get_qrcode_status'):
            entered.set()
            if not release.wait(10):
                raise AssertionError("status poll was never released")
        return server(url, method, headers, body, timeout)

    binding.client_factory = lambda account=None: WeixinClient(account, transport=transport)
    server.statuses = [dict(status='confirmed', **ACCOUNT)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        poll = pool.submit(binding.get, ACTOR, old)
        try:
            assert entered.wait(5)
            assert pool.submit(binding.unbind, ACTOR).result(timeout=3) == {'status': 'unbound'}
            if replace:
                replacement = binding.start(ACTOR)['session_id']
                assert replacement != old
        finally:
            release.set()
        assert poll.result(timeout=5) == {'status': 'expired'}
    assert adapter.store.account(ACTOR) is None
    if replace:
        assert adapter.store.binding(ACTOR, replacement)['status'] == 'wait'


@pytest.mark.parametrize(('early', 'late', 'expected'), [
    ('scaned', 'wait', 'scaned'),
    ('scaned', 'confirmed', 'active'),
    ('expired', 'confirmed', 'wait'),
])
def test_parallel_weixin_polls_preserve_the_current_qr(bridge, early, late, expected):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    adapter, server, _, binding = bridge
    binding.unbind(ACTOR)
    session = binding.start(ACTOR)['session_id']
    entered = Event()
    release = Event()

    def delayed_status(url, method, headers, body, timeout):
        entered.set()
        if not release.wait(10):
            raise AssertionError("status poll was never released")
        return json.dumps({'ret': 0, 'status': late, **ACCOUNT}).encode(), {}

    slow = WeixinBinding(adapter.store.router, lambda: WeixinClient(transport=delayed_status))
    server.statuses = [dict(status=early)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(slow.get, ACTOR, session)
        try:
            assert entered.wait(5)
            observed = pool.submit(binding.get, ACTOR, session).result(timeout=3)
        finally:
            release.set()
        assert pending.result(timeout=5)['status'] == expected
    if expected == 'active':
        assert adapter.store.account(ACTOR)['ilink_bot_id'] == ACCOUNT['ilink_bot_id']
    else:
        assert adapter.store.account(ACTOR) is None
        assert adapter.store.binding(ACTOR, session)['attempt'] == observed['attempt']
        assert observed['attempt'] == (2 if early == 'expired' else 1)


def test_sender_dedup_uint64_reference_and_channel_isolation(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server, sender='stranger')
    assert not portal.delivered
    incoming(adapter, server)
    incoming(adapter, server)
    assert len(portal.delivered) == 1 and not server.sent
    request = portal.delivered[0][2]['message_id']
    portal.answer(FACADE, request, 'reply', 'answer', member='Helper')
    adapter.refresh(ACTOR)
    assert server.sent[0]['item_list'][0]['text_item']['text'] == '**Helper**\n\nanswer'
    incoming(adapter, server, 'follow up', 2, reference=2**64 - 1)
    assert portal.delivered[-1][2]['quote'] == {'message_id': 'reply'}
    assert not adapter.router.store.watched_chats()


def test_help_has_no_portal_or_typing_roundtrips_and_keeps_grouped_layout(bridge, monkeypatch, capsys):
    adapter, server, portal, _ = bridge
    monkeypatch.setattr(portal, 'personal_assistant', lambda *a: pytest.fail('help queried Portal'))
    incoming(adapter, server, '/help')
    assert len(server.sent) == 1
    body = server.sent[0]['item_list'][0]['text_item']['text']
    assert '手机助手' in body and '发消息' in body and '命令' in body and '/route' in body
    assert not any(req[0].path.endswith(('getconfig', 'sendtyping')) for req in server.requests)
    assert 'dispatch_ms=' in capsys.readouterr().err


def test_unbind_rebind_keeps_personal_target(bridge):
    adapter, server, portal, binding = bridge
    incoming(adapter, server, 'before rebind')
    target = portal.delivered[-1][0]
    binding.unbind(ACTOR)
    adapter.store.save_account(ACTOR, ACCOUNT)
    incoming(adapter, server, 'after rebind', 2)
    assert portal.delivered[-1][0] == target


@pytest.mark.parametrize('work_state', ['queued', 'running', 'unknown'])
def test_withdraw_then_resend_waits_for_work_and_delivers_reply_once(bridge, work_state):
    adapter, server, portal, _ = bridge
    incoming(adapter, server, 'first request', 1)
    first = portal.delivered[-1][2]['message_id']
    portal.states[(FACADE, first)] = {
        'state': 'cancelled', 'reply_message_ids': [],
        'error': {'code': 'queue_withdrawn'},
        'work': {'state': 'cancelled', 'kind': 'primary', 'delivery': 'pending'},
    }
    incoming(adapter, server, 'replacement request', 2)
    second = portal.delivered[-1][2]['message_id']
    # Delivery can finish before the execution; this is not a final answer.
    portal.states[(FACADE, second)] = {
        'state': 'completed', 'reply_message_ids': [],
        'work': {'state': work_state, 'kind': 'appended', 'delivery': 'delivered'},
    }
    adapter.refresh(ACTOR)
    assert not adapter.router.store.input(first)['open']
    assert adapter.router.store.input(second)['open']
    portal.answer(FACADE, second, 'replacement-reply', 'replacement answer')
    portal.states[(FACADE, second)]['work'] = {'state': 'completed'}
    adapter.refresh(ACTOR)
    adapter.refresh(ACTOR)
    assert [msg['item_list'][0]['text_item']['text'] for msg in server.sent].count('replacement answer') == 1
    assert not adapter.router.store.input(second)['open']
    assert not adapter.store.pending(chat_key('bot'))


def test_quota_pause_reopen_and_ordered_resume(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    request = portal.delivered[0][2]['message_id']
    portal.answer(FACADE, request, 'reply', 'answer')
    server.reject = -2
    adapter.refresh(ACTOR)
    attempts = len([r for r in server.requests if r[0].path.endswith('sendmessage')])
    adapter.refresh(ACTOR)
    assert len([r for r in server.requests if r[0].path.endswith('sendmessage')]) == attempts
    assert adapter.router.store.input(request)['open']
    server.reject = 0
    incoming(adapter, server, '/where', 2)
    assert server.sent[0]['item_list'][0]['text_item']['text'] == 'answer'
    assert not adapter.store.pending(chat_key('bot'))
    assert not adapter.router.store.input(request)['open']


def test_long_response_more_and_notification_reservation(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'long', 'x' * 8500)
    adapter.refresh(ACTOR)
    assert len(server.sent) == 1 and '（第 1/3 段，回复 /more 继续）' in server.sent[0]['item_list'][0]['text_item']['text']
    incoming(adapter, server, '/more', 2)
    assert len(server.sent) == 2
    assert '（第 2/3 段，回复 /more 继续）' in server.sent[1]['item_list'][0]['text_item']['text']
    adapter.budget = 3
    adapter.respond(ACTOR, {'messages': [{'text': str(i)} for i in range(6)]})
    assert '回复任意消息' in server.sent[-1]['item_list'][0]['text_item']['text']
    assert adapter.store.pending(chat_key('bot'))


def test_numbered_question_back_and_answer(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'questions', 'choose', parts=[{
        'type': 'async_questions', 'answer_message_id': 'answer', 'questions': [
            {'title': 'First', 'options': ['A', 'B']}, {'title': 'Second'}]}])
    adapter.refresh(ACTOR)
    incoming(adapter, server, '2', 2)
    incoming(adapter, server, '/where', 3)
    assert adapter.router.store.active_question(chat_key('bot'))['step'] == 1
    incoming(adapter, server, '/back', 4)
    incoming(adapter, server, '1', 5)
    incoming(adapter, server, 'custom', 6)
    assert portal.delivered[-1][2]['content_parts'][1]['answers'][0]['answer'] == 'A'
    assert not adapter.router.store.active_question(chat_key('bot'))


def test_last_error_names_its_source_and_clears_after_success(bridge):
    from management_portal.hatg.contracts import InstructionError
    from management_portal.features.telepus.weixin_adapter import failure_label
    adapter, server, _, _ = bridge
    incoming(adapter, server)
    server.reject = -2
    adapter.respond(ACTOR, {'messages': [{'text': 'held'}]})
    assert adapter.store.account(ACTOR)['last_error'] == '微信接口失败（iLink -2）'
    server.reject = 0
    incoming(adapter, server, '/where', 2)  # a successful poll: the binding works again
    assert adapter.store.account(ACTOR)['last_error'] == ''
    portal_error = InstructionError('instruction.failed', 'PRIVATE upstream', commit_state='unknown')
    portal_error.telepus_instruction = 'GetMailbox'
    adapter._failure(ACTOR, portal_error)
    assert adapter.store.account(ACTOR)['last_error'] == 'Portal GetMailbox 调用失败（instruction.failed）'
    assert 'iLink' not in adapter.store.account(ACTOR)['last_error']
    incoming(adapter, server, '/where', 3)
    assert adapter.store.account(ACTOR)['last_error'] == ''
    assert failure_label(ConnectionResetError('PRIVATE')) == '网络连接失败'
    assert failure_label(RuntimeError('PRIVATE')) == '处理失败（RuntimeError）'


def test_expired_stops_delivery_and_media_round_trip(bridge):
    adapter, server, _, _ = bridge
    incoming(adapter, server)
    server.reject = -14
    adapter.respond(ACTOR, {'messages': [{'text': 'failed'}]})
    assert adapter.store.account(ACTOR)['status'] == 'expired'
    assert 'test-private' not in adapter.store.account(ACTOR)['last_error']
    client = adapter.client_factory(ACCOUNT)
    item = client.upload(b'hello file', 'sample.txt', 'text/plain')
    assert client.download(item['file_item']) == b'hello file'
    assert crypt(server.encrypted, server.key, decrypt=True) == b'hello file'


def test_untrusted_redirect_rejected_without_secret(bridge):
    _, server, _, binding = bridge
    binding.unbind(ACTOR)
    session = binding.start(ACTOR)['session_id']
    server.statuses = [dict(status='scaned_but_redirect', redirect_host='evil.example')]
    with pytest.raises(WeixinError, match='invalid_host'):
        binding.get(ACTOR, session)


def test_pending_delivery_survives_adapter_restart_and_network_retry(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'retry', 'retry content')
    original = adapter.client_factory
    def unavailable(account=None):
        client = original(account)
        client.send = lambda *a, **k: (_ for _ in ()).throw(WeixinError('network', 'http'))
        return client
    adapter.client_factory = unavailable
    adapter.refresh(ACTOR)
    assert adapter.store.budget(chat_key('bot')) == (0, False)
    restarted = WeixinAdapter(RouterCore(store=RouterStore(adapter.router.store.schema), portal=portal), client_factory=original)
    from tests.support.telepus_bridge_support import make_weixin_retry_due
    make_weixin_retry_due(restarted.router.store, ACTOR)
    restarted.flush(ACTOR)
    assert server.sent[0]['item_list'][0]['text_item']['text'] == 'retry content'
    assert not restarted.store.pending(chat_key('bot'))


def test_history_full_file_and_skip(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'answer', 'history ' * 180)
    incoming(adapter, server, '/history', 2)
    assert '/full 1' in server.sent[-1]['item_list'][0]['text_item']['text']
    incoming(adapter, server, '/full 1', 3)
    assert any(('history ' * 180).strip() in i['item_list'][0].get('text_item', {}).get('text', '') for i in server.sent)
    token = adapter.router.store.create_attachment_delivery(chat_id=chat_key('bot'), telegram_user_id='scanner',
        portal_actor=ACTOR, source_message_id='answer', attachment={'filename': 'a.txt'})
    adapter.router.store.set_meta('weixin-control:' + chat_key('bot') + ':/file:1', 'att:' + token)
    incoming(adapter, server, '/file 1', 4)
    assert server.sent[-1]['item_list'][0]['type'] == 4
    adapter.router.store.open_question_session(chat_id=chat_key('bot'), resident_id=FACADE, source_message_id='q',
        answer_message_id='qa', questions=[{'title': 'Q'}], lendable=False)
    incoming(adapter, server, '/skip', 5)
    assert portal.closed == [(FACADE, 'q')]


def test_member_credentials_cannot_be_approved_by_number_or_free_text(bridge):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    adapter.router.store.open_question_session(chat_id=chat_key('bot'), resident_id=FACADE, source_message_id='q',
        answer_message_id='qa', questions=[{'title': 'Approve', 'credentials': [{'a': '@admin', 'resource_id': FACADE}]}], lendable=False)
    incoming(adapter, server, '同意交出这些权限', 2)
    assert len(portal.delivered) == 1
    incoming(adapter, server, '1', 3)
    assert portal.delivered[-1][3]['credentials'] is None
    assert portal.delivered[-1][2]['content_parts'][1]['answers'][0]['answer'] == '不交出'


def test_rebinding_preserves_pending_but_does_not_reuse_external_id_mapping(bridge):
    adapter, server, portal, binding = bridge
    incoming(adapter, server)
    local_id = adapter.store.local_id(chat_key('bot'), 'quoted-external-id')
    adapter.quotes.remember(chat_key('bot'), local_id, 'retained quote')
    adapter.store.enqueue(chat_key('bot'), {'text': 'pending'})
    adapter.store.update(ACTOR, status='expired')
    session = binding.start(ACTOR)['session_id']
    server.statuses = [{'status': 'confirmed', **ACCOUNT, 'ilink_bot_id': 'newbot'}]
    assert binding.get(ACTOR, session)['status'] == 'active'
    assert adapter.quotes.find(chat_key('newbot'), local_id) == 'retained quote'
    assert adapter.quotes.find(chat_key('bot'), local_id) == ''
    assert adapter.store.external_id(chat_key('bot'), local_id) == 'quoted-external-id'
    assert adapter.store.external_id(chat_key('newbot'), local_id) == ''
    assert adapter.store.pending(chat_key('newbot'))
    incoming(adapter, server, 'new message', 1)
    assert len(portal.delivered) == 2
    assert server.sent[0]['item_list'][0]['text_item']['text'] == 'pending'


def test_reply_images_are_sent_as_media_and_inbound_media_is_decrypted(bridge, monkeypatch, tmp_path):
    import management_portal.features.telepus.weixin_adapter as implementation
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    monkeypatch.setattr(portal, 'attachments', lambda *args: [{'filename': 'a.png', 'content_type': 'image/png'}])
    monkeypatch.setattr(portal, 'read_attachment', lambda *args: {'filename': 'a.png', 'content_type': 'image/png', 'data': b'image bytes'})
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'image', '![image](workspace_111111111111/file/a.png)')
    adapter.refresh(ACTOR)
    assert server.sent[-1]['item_list'][0]['type'] == 2
    media = server.sent[-1]['item_list'][0]
    monkeypatch.setattr(implementation, 'portal_path', lambda area: tmp_path)
    server.messages = [dict(message_id=2, from_user_id='scanner', message_type=1,
                           context_token='test-context', item_list=[media])]
    adapter.poll_once(ACTOR)
    assert '[image:' in portal.delivered[-1][2]['content_parts'][0]['text']
    assert next(tmp_path.rglob('*.jpg')).read_bytes() == b'image bytes'


@pytest.mark.parametrize('filename,media_type', [('report.pdf', 'application/pdf'), ('source.zip', 'application/zip')])
def test_reply_files_auto_send_once_and_can_be_resent(bridge, monkeypatch, filename, media_type):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    monkeypatch.setattr(portal, 'attachments', lambda *args: [{'filename': filename, 'content_type': media_type}])
    monkeypatch.setattr(portal, 'read_attachment', lambda *args: {'filename': filename, 'content_type': media_type, 'data': b'file bytes'})
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'file-answer', 'Your file')
    adapter.refresh(ACTOR)
    files = lambda: [m for m in server.sent if m['item_list'][0]['type'] == 4]
    assert len(files()) == 1
    assert crypt(server.encrypted, server.key, decrypt=True) == b'file bytes'
    adapter.refresh(ACTOR)
    assert len(files()) == 1
    incoming(adapter, server, '/file 1', 2)
    assert len(files()) == 2


def _pdf_reply(bridge, monkeypatch, *, labels=("自建样本",)):
    import base64
    from io import BytesIO
    from PIL import Image
    from management_portal.features.telepus.portal_client import PortalClient

    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    pdf = BytesIO()
    Image.new("RGB", (32, 24), "white").save(pdf, "PDF")
    data = pdf.getvalue()
    client = PortalClient("weixin")
    addresses = [f"workspace_222222222222/file/report%20{i}.pdf" for i in range(len(labels))]

    def call(actor, instruction, arguments):
        assert actor == ACTOR
        if instruction == "GetResident":
            return {"resident": {}}
        assert instruction == "ReadResource" and arguments["address"] in addresses
        return {"content_type": "application/pdf", "base64": base64.b64encode(data).decode()}

    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(portal, "attachments", client.attachments)
    monkeypatch.setattr(portal, "read_attachment", client.read_attachment)
    links = "\n".join(f"[{label}]({address})" for label, address in zip(labels, addresses))
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "test-pdf", links)
    return data


def test_pdf_first_send_and_resend_only_requested_file(bridge, monkeypatch):
    """两个附件首发各一次，按编号只重发所选附件，重放入站不会追加发送。"""
    adapter, server, _, _ = bridge
    data = _pdf_reply(bridge, monkeypatch, labels=("甲", "乙"))
    adapter.refresh(ACTOR)
    assert crypt(server.encrypted, server.key, decrypt=True) == data
    adapter.refresh(ACTOR)
    incoming(adapter, server, "/file 2", 2)
    incoming(adapter, server, "/file 2", 2)
    filenames = [m["item_list"][0]["file_item"]["file_name"] for m in server.sent if m["item_list"][0]["type"] == 4]
    assert filenames == ["甲.pdf", "乙.pdf", "乙.pdf"]
    assert crypt(server.encrypted, server.key, decrypt=True) == data


def _run_retry(adapter):
    from tests.support.telepus_bridge_support import make_weixin_retry_due
    make_weixin_retry_due(adapter.router.store, ACTOR)
    adapter.flush(ACTOR)


@pytest.mark.parametrize("stage", ["getuploadurl", "upload"])
def test_file_network_retry_keeps_one_ordered_delivery(bridge, monkeypatch, stage):
    """申请地址和 CDN 上传断线后，原任务在重启后恢复，刷新和重复入站不会多发。"""
    adapter, server, portal, _ = bridge
    data = _pdf_reply(bridge, monkeypatch)
    failed = False

    def transport(url, method, headers, body, timeout):
        nonlocal failed
        if not failed and url.split("?")[0].endswith("/" + stage):
            failed = True
            raise WeixinError("network", "http")
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    assert failed
    assert not any("文件发送失败" in str(message) for message in server.sent)
    [pending] = adapter.store.pending(chat_key("bot"))
    assert pending["item"]["retry_command"] == "/file 1"
    from management_portal.features.telepus import outbound_tasks as outbound
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT last_error FROM {outbound.table()} WHERE kind=? AND task_id=?",
                        (outbound.WEIXIN, pending["id"])).fetchone()
    step = "getuploadurl" if stage == "getuploadurl" else "cdn_upload"
    assert row["last_error"] == f"iLink {step}: network"
    restarted = WeixinAdapter(RouterCore(store=RouterStore(adapter.router.store.schema), portal=portal),
                              client_factory=adapter._client_factory)
    with monkeypatch.context() as patch:
        patch.setattr(restarted, "_schedule", lambda task_id: None)
        incoming(restarted, server, "/file 1", 2)
    assert len(restarted.store.pending(chat_key("bot"))) == 1
    _run_retry(restarted)
    restarted.refresh(ACTOR)
    incoming(restarted, server, "/file 1", 2)
    [file] = [msg["item_list"][0]["file_item"] for msg in server.sent if msg["item_list"][0]["type"] == 4]
    assert file["file_name"] == "自建样本.pdf"
    assert crypt(server.encrypted, server.key, decrypt=True) == data
    assert not restarted.store.pending(chat_key("bot"))


def test_file_retry_exhaustion_and_numbered_resend(bridge, monkeypatch):
    """耗尽上传重试后提示本附件编号，同一条重发指令只送一次。"""
    adapter, server, portal, _ = bridge
    data = _pdf_reply(bridge, monkeypatch)
    chat = chat_key("bot")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "5")
    attempts = 0

    def transport(url, method, headers, body, timeout):
        nonlocal attempts
        if url.split("?")[0].endswith("/upload"):
            attempts += 1
            if attempts <= 3:
                raise WeixinError("network", "http")
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    _run_retry(adapter)
    _run_retry(adapter)
    assert attempts == 3
    assert not adapter.store.pending(chat)
    assert server.sent[-1]["item_list"][0]["text_item"]["text"] == "文件发送失败，请发送 /file 6 重试。"
    assert not any(m["item_list"][0]["type"] == 4 for m in server.sent)
    incoming(adapter, server, "/file 5", 2)
    assert attempts == 3
    incoming(adapter, server, "/file 6", 3)
    incoming(adapter, server, "/file 6", 3)
    adapter.refresh(ACTOR)
    assert attempts == 4
    [file] = [msg["item_list"][0]["file_item"] for msg in server.sent if msg["item_list"][0]["type"] == 4]
    assert file["file_name"].endswith(".pdf")
    assert crypt(server.encrypted, server.key, decrypt=True) == data


def test_file_notice_retry_does_not_upload_again(bridge, monkeypatch):
    """失败通知丢失确认时只补发该通知，保留上传失败的回执。"""
    from management_portal.features.telepus import outbound_tasks as outbound

    adapter, server, portal, _ = bridge
    _pdf_reply(bridge, monkeypatch)
    uploads, notices = [], []

    def transport(url, method, headers, body, timeout):
        if url.split("?")[0].endswith("/getuploadurl"):
            uploads.append(1)
            raise WeixinError("too_large", "upload")
        if url.endswith("/sendmessage") and uploads:
            notices.append(json.loads(body)["msg"]["client_id"])
            if len(notices) == 1:
                raise WeixinError("network", "http")
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat_key("bot"))
    _run_retry(adapter)
    assert len(uploads) == 1 and len(notices) == 2 and notices[0] == notices[1]
    assert "/file 1" in server.sent[-1]["item_list"][0]["text_item"]["text"]
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT state, last_error, result_ref FROM {outbound.table()} WHERE kind=? AND task_id=?",
                        (outbound.WEIXIN, pending["id"])).fetchone()
    assert row["state"] == "failed" and row["last_error"] == "iLink upload: too_large"
    assert row["result_ref"]["notice_message_id"]


def test_auto_file_survives_budget_pause_and_restart(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    monkeypatch.setattr(portal, 'attachments', lambda *args: [{'filename': 'report.pdf', 'content_type': 'application/pdf'}])
    monkeypatch.setattr(portal, 'read_attachment', lambda *args: {'filename': 'report.pdf', 'content_type': 'application/pdf', 'data': b'pdf'})
    adapter.budget = 2  # Reply uses the available slot; file remains queued.
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'pdf-answer', 'Your PDF')
    adapter.refresh(ACTOR)
    assert any(row['item'].get('attachment_token') for row in adapter.store.pending(chat_key('bot')))
    restarted = WeixinAdapter(RouterCore(store=RouterStore(adapter.router.store.schema), portal=portal), client_factory=adapter.client_factory)
    incoming(restarted, server, 'continue', 2)
    assert sum(m['item_list'][0]['type'] == 4 for m in server.sent) == 1
    assert not any(row['item'].get('attachment_token') for row in restarted.store.pending(chat_key('bot')))


def test_auto_file_upload_failure_gives_exact_retry_command(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    monkeypatch.setattr(portal, 'attachments', lambda *args: [{'filename': 'report.pdf', 'content_type': 'application/pdf'}])
    monkeypatch.setattr(portal, 'read_attachment', lambda *args: {'filename': 'report.pdf', 'content_type': 'application/pdf', 'data': b'pdf'})
    original = adapter.client_factory
    def failing(account=None):
        client = original(account)
        client.upload = lambda *a, **kw: (_ for _ in ()).throw(WeixinError('upload unavailable', 'http'))
        return client
    adapter.client_factory = failing
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'failed-pdf', 'Your PDF')
    adapter.refresh(ACTOR)
    assert '文件发送失败，请发送 /file 1 重试。' in server.sent[-1]['item_list'][0]['text_item']['text']
    adapter.client_factory = original
    incoming(adapter, server, '/file 1', 2)
    assert server.sent[-1]['item_list'][0]['type'] == 4


def test_weixin_layout_separates_blocks_keeps_links_and_folds_wide_tables():
    """Weixin layout: blocks apart, lists/quotes/code intact, wide tables as rows, phone-usable links."""
    from management_portal.features.telepus.weixin_format import format_text, segment_text

    text = format_text('**成员**\n第一句。\n- 甲\n- 乙\n  续行\n之后的话。\n> 引用一\n> 引用二\n回到正文。\n'
                       '[设计](https://example.com/a?b=1) 与 [页面](/resource/knowledge?item=x)\n'
                       '```\n第一行\n第二行\n```\n'
                       '| 项 | 状态 | 负责人 |\n| --- | --- | --- |\n| 绑定 | 已上线 | 甲 |\n\n'
                       '| 键 | 值 |\n|---|---|\n| a | 1 |')
    assert text.startswith('**成员**\n\n第一句。\n\n- 甲\n- 乙\n  续行\n\n之后的话。\n\n> 引用一\n> 引用二\n\n回到正文。')
    assert '[设计](https://example.com/a?b=1) 与 页面' in text
    assert '```\n第一行\n第二行\n```' in text
    assert '**绑定**\n\n- 状态：已上线\n- 负责人：甲' in text
    assert '| 键 | 值 |\n|---|---|\n| a | 1 |' in text
    assert '\n\n\n' not in text
    assert segment_text(['only'], 1) == 'only'
    assert segment_text(['b', 'c'], 3).endswith('（第 2/3 段，回复 /more 继续）')
    assert segment_text(['c'], 3).endswith('（第 3/3 段，完）')


def test_outbound_generation_survives_reopen_and_advances_after_definite_failure(bridge):
    from management_portal.features.telepus import outbound_tasks as outbound

    adapter, _, _, _ = bridge
    chat = chat_key("bot")
    store = adapter.router.store
    item = {"text": "one", "delivery": "m", "generation": 0}
    with store.transaction():
        assert outbound.delivery_generation(store, chat, "m") == 0
        task = adapter.store.enqueue(chat, item)
        assert adapter.store.enqueue(chat, item) is None
    assert outbound.delivery_generation(store, chat, "m") is None
    with store.transaction() as conn:
        conn.execute(f"UPDATE {outbound.table()} SET state='failed',ended_at=now() WHERE kind=? AND task_id=?",
                     (outbound.WEIXIN, task))
    outbound.release_delivery(store, chat, item)
    next_gen = outbound.delivery_generation(store, chat, "m")
    assert next_gen == 1
    again = adapter.store.enqueue(chat, {**item, "generation": next_gen})
    assert again != task and again.endswith(".1.text.0")
    assert outbound.delivery_generation(store, chat, "m") is None


def test_pdf_cdn_header_receipt_survives_body_disconnect(bridge, monkeypatch):
    """CDN returned the encrypted reference, then closed its unused response body."""
    from management_portal.features.telepus import weixin_http

    adapter, server, _, _ = bridge
    data = _pdf_reply(bridge, monkeypatch)
    seen = []

    class Response:
        status = 200
        def __init__(self):
            self.headers = {"X-Encrypted-Param": "test-download"}

        def read(self, size):
            raise ConnectionResetError("private URL must not escape")

    class Connection:
        sock = None

        def __init__(self, host, port, timeout):
            pass

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            seen.append((method, bytes(body)))

        def getresponse(self):
            return Response()

        def close(self):
            seen.append("closed")

    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    monkeypatch.setattr("management_portal.features.telepus.weixin_client.HTTP", weixin_http.WeixinHTTP())

    def transport(url, method, headers, body, timeout):
        if headers.get("Content-Type") == "application/octet-stream":
            return WeixinClient._http(url, method, headers, body, timeout)
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [file] = [m["item_list"][0]["file_item"] for m in server.sent if m["item_list"][0]["type"] == 4]
    assert file["file_name"].endswith(".pdf")
    assert len(seen) == 2 and seen[0][0] == "POST" and seen[1] == "closed"
    assert crypt(seen[0][1], server.key, decrypt=True) == data
    assert not adapter.store.pending(chat_key("bot"))


def test_pdf_number_eight_failures_retain_stages_and_recover(bridge, monkeypatch):
    from management_portal.features.telepus import outbound_tasks as outbound

    adapter, server, _, _ = bridge
    chat = chat_key("bot")
    data = _pdf_reply(bridge, monkeypatch)
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "7")
    failures = ["getuploadurl", "upload", "upload"]

    def transport(url, method, headers, body, timeout):
        if failures and url.split("?")[0].endswith("/" + failures[0]):
            failures.pop(0)
            raise WeixinError("network", "http")
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat)
    _run_retry(adapter)
    _run_retry(adapter)
    assert not failures and not adapter.store.pending(chat)
    assert server.sent[-1]["item_list"][0]["text_item"]["text"] == "文件发送失败，请发送 /file 8 重试。"
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT state,progress,result_ref FROM {outbound.table()} WHERE kind=? AND task_id=?",
                        (outbound.WEIXIN, pending["id"])).fetchone()
    assert row["state"] == "failed" and row["result_ref"]["notice_message_id"]
    assert row["progress"]["upload_failures"] == [
        "iLink getuploadurl: network", "iLink cdn_upload: network", "iLink cdn_upload: network"]
    assert not any(m["item_list"][0]["type"] == 4 for m in server.sent)
    incoming(adapter, server, "/file 8", 3)
    incoming(adapter, server, "/file 8", 3)
    [file] = [m["item_list"][0]["file_item"] for m in server.sent if m["item_list"][0]["type"] == 4]
    assert file["file_name"].endswith(".pdf")
    assert crypt(server.encrypted, server.key, decrypt=True) == data


def test_cdn_retry_changes_peer_and_classifies_transport_without_leaking_urls(monkeypatch):
    from management_portal.features.telepus import weixin_http

    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *args: {"upload_param": "private-query"})
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    peers = ["192.0.2.1", "192.0.2.2", "192.0.2.3"]
    dialed, written = [], []

    def addresses(host, port, **kwargs):
        assert host == "novac2c.cdn.weixin.qq.com"
        return [(2, 1, 6, "", (peer, port)) for peer in peers]

    def dial(addr, timeout, source_address):
        dialed.append(addr[0])

    class Connection:
        sock = None

        def __init__(self, host, port, timeout):
            self.address = (host, port)

        def connect(self):
            self._create_connection(self.address, self.timeout, None)

        def request(self, method, path, body, headers):
            written.append(method)
            if len(written) == 1:
                raise TimeoutError("private-query")

        def getresponse(self):
            from types import SimpleNamespace
            return SimpleNamespace(status=503 if len(written) == 2 else 200,
                                   headers={"X-Encrypted-Param": "receipt"})

        def close(self):
            pass

    monkeypatch.setattr(weixin_http.socket, "getaddrinfo", addresses)
    monkeypatch.setattr(weixin_http.socket, "create_connection", dial)
    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    for retry, reason in enumerate(("write_timeout", "response_http_503")):
        with pytest.raises(WeixinError) as caught:
            client.upload(b"test", "test.pdf", "application/pdf", retry=retry)
        assert str(caught.value) == f"iLink cdn_upload: network ({reason})"
    assert client.upload(b"test", "test.pdf", "application/pdf", retry=2)["type"] == 4
    assert dialed == peers and written == ["POST"] * 3


def test_upload_requires_ticket_then_cdn_receipt_before_sending():
    calls = []

    def transport(url, method, headers, body, timeout):
        calls.append(method)
        if len(calls) == 1:
            return b'{"ret":0}', {}
        if len(calls) == 2:
            return b'{"upload_param":"private"}', {}
        return b"", {}

    client = WeixinClient(ACCOUNT, transport=transport)
    with pytest.raises(WeixinError, match="getuploadurl: invalid_response"):
        client.upload(b"test", "test.pdf", "application/pdf")
    assert len(calls) == 1
    with pytest.raises(WeixinError, match="cdn_receipt: missing_upload_reference"):
        client.upload(b"test", "test.pdf", "application/pdf")
    assert len(calls) == 3


def test_large_pdf_loopback_fixed_length_and_status(monkeypatch):
    from http.client import HTTPConnection
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from io import BytesIO
    from threading import Thread

    from PIL import Image

    from management_portal.features.telepus import weixin_http

    pdf = BytesIO()
    Image.effect_noise((800, 800), 100).convert("RGB").save(pdf, "PDF")
    data = pdf.getvalue()
    assert len(data) > 65536
    received = []
    statuses = iter([403, 202, 200])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.headers.get("Transfer-Encoding"), self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(next(statuses))
            self.send_header("X-Encrypted-Param", "reference")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    monkeypatch.setattr(weixin_http, "HTTPSConnection",
                        lambda host, port, timeout: HTTPConnection("127.0.0.1", server.server_port, timeout=timeout))
    client = WeixinClient(ACCOUNT)
    tickets = []

    def ticket(operation, payload):
        tickets.append(bytes.fromhex(payload["aeskey"]))
        return {"upload_param": "private-param"}

    monkeypatch.setattr(client, "request", ticket)
    try:
        for code, status in (("http_rejected", 403), ("network", 202)):
            with pytest.raises(WeixinError) as caught:
                client.upload(data, "large.pdf", "application/pdf")
            assert caught.value.code == code and caught.value.detail == f"response_http_{status}"
        item = client.upload(data, "large.pdf", "application/pdf")
        assert item["file_item"]["file_name"] == "large.pdf"
        assert len(received) == len(tickets) == 3
        for (encoding, body), key in zip(received, tickets):
            assert encoding is None and crypt(body, key, decrypt=True) == data
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_file_send_receipt_loss_keeps_client_id_and_distinct_stage(bridge, monkeypatch):
    from management_portal.features.telepus import outbound_tasks as outbound

    adapter, server, _, _ = bridge
    _pdf_reply(bridge, monkeypatch)
    ids = []

    def transport(url, method, headers, body, timeout):
        if url.endswith("/sendmessage"):
            message = json.loads(body)["msg"]
            if message["item_list"][0]["type"] == 4:
                ids.append(message["client_id"])
                if len(ids) == 1:
                    server(url, method, headers, body, timeout)
                    raise WeixinError("network", "http", detail="response_disconnect")
                # Simulate the server recognizing the earlier client_id.
                return b'{"ret":0,"message_id":42}', {}
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat_key("bot"))
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT last_error,progress FROM {outbound.table()} WHERE kind=? AND task_id=?",
                        (outbound.WEIXIN, pending["id"])).fetchone()
    assert row["last_error"] == "iLink sendmessage: network (response_disconnect)"
    assert "upload_error" not in row["progress"]
    _run_retry(adapter)
    assert len(ids) == 2 and ids[0] == ids[1]
    assert len([m for m in server.sent if m["item_list"][0]["type"] == 4]) == 1
    assert not adapter.store.pending(chat_key("bot"))


def test_cdn_proxy_upload_keeps_proxy_and_skips_unused_body(monkeypatch):
    from io import BytesIO

    from management_portal.features.telepus import weixin_client, weixin_http

    monkeypatch.setattr(weixin_http, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(weixin_http, "getproxies", lambda: {"https": "https://proxy.invalid"})
    monkeypatch.setattr(weixin_http, "HTTPSConnection", lambda *a, **kw: pytest.fail("bypassed proxy"))
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *a: {"upload_param": "private"})
    response = BytesIO(b"unused")
    response.status = 200
    response.headers = {"x-encrypted-param": "receipt"}
    monkeypatch.setattr(response, "read", lambda *a: pytest.fail("read unused body"))
    monkeypatch.setattr(weixin_client, "urlopen", lambda *a, **kw: response)
    assert client.upload(b"test", "test.pdf", "application/pdf")["type"] == 4
    assert response.closed
