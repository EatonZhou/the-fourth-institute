"""Weixin push noise controls: platform failure notices and the question digest.

Isolated Portal/iLink fixtures; no real users or Weixin sends.
"""
import pytest

from management_portal.telepus.notifications import DIGEST_SECONDS, Notifications
from management_portal.telepus.router_store import SCHEMA_VERSION
from management_portal.telepus.weixin_store import chat_key
from tests.cases.test_telepus_bridge import chat  # noqa: F401
from tests.cases.test_telepus_notifications import reminder, enable, due, question  # noqa: F401
from tests.cases.test_telepus_mention_reply import deliver, sent_text
from tests.cases.test_telepus_weixin import bridge  # noqa: F401
from tests.cases.telepus_bridge_support import ACTOR, FACADE, MEMBER, telepus_schema  # noqa: F401


def proactive(chat, message_id, text, business_ref=''):
    message = {'message_id': message_id, 'role': 'agent', 'recipients': [{'kind': 'user', 'id': ACTOR}],
               'content_parts': [{'type': 'text', 'text': text}],
               **({'business_ref': business_ref} if business_ref else {})}
    chat.portal.event_log[FACADE].append({'event_type': 'conversation.message.appended', 'payload': {'message': message}})


def pushed(chat):
    return [item['text'] for item in chat.refresh()]


@pytest.mark.parametrize('forward', [True, False])
def test_lineage_failure_notices_follow_the_setting(chat, forward):
    chat.send('hello')  # starts watching the facade
    if not forward:
        assert Notifications(chat.store).update(ACTOR, lineage_failure=False)['lineage_failure'] is False
    proactive(chat, 'msg_failure', '未登记的指令：MaintainFamilyRecovery', 'lineage-failure:lineage_aaaaaaaaaaaa')
    proactive(chat, 'msg_other', '构建完成', 'family-progress/x')
    texts = '\n'.join(pushed(chat))
    assert ('MaintainFamilyRecovery' in texts) is forward
    assert '构建完成' in texts


def test_settings_default_and_validation(reminder):
    r = reminder
    assert r.notices.settings_view(ACTOR) == {'mention': False, 'question': 'off', 'lineage_failure': True}
    with r.adapter.store.lock(ACTOR):
        assert r.notices.update(ACTOR, question='digest', lineage_failure=False) == {
            'mention': False, 'question': 'digest', 'lineage_failure': False}
        assert r.notices.preferences(ACTOR) == {'mention': False, 'question': True}
        assert r.notices.update(ACTOR, question='each')['question'] == 'each'
        for bad in ({'question': 'sometimes'}, {'lineage_failure': 'off'}, {'mute': True}):
            with pytest.raises(ValueError):
                r.notices.update(ACTOR, **bad)


def digest_mode(r):
    with r.adapter.store.lock(ACTOR):
        r.notices.update(ACTOR, question='digest')
    r.notices.scan(ACTOR)


def asked(message, resident=FACADE, title='助手'):
    return {**question(message), 'resident_id': resident, 'title': title}


def test_digest_one_count_only_summary_per_window(reminder):
    r = reminder
    digest_mode(r)
    r.box['pending_requests'] = [asked('a'), asked('b'), asked('c', MEMBER, '设备界面')]
    due(r)
    texts = [m['item_list'][0]['text_item']['text'] for m in r.server.sent]
    assert texts == ['❓ 3 个问题在等你：助手 2、设备界面 1（回 Portal 回答）']
    assert not r.notices.pending(ACTOR)
    # A new question inside the window waits; one already handled is not counted.
    r.box['pending_requests'] = [asked('a'), asked('d'), asked('e')]
    r.now[0] += 60
    due(r)
    assert len(r.server.sent) == 1
    r.box['pending_requests'] = [asked('a'), asked('e')]
    r.now[0] += DIGEST_SECONDS
    due(r)
    assert sent_text(r) == '❓ 1 个问题在等你：助手 1（回 Portal 回答）'


def test_digest_with_nothing_pending_sends_nothing(reminder):
    r = reminder
    digest_mode(r)
    r.box['pending_requests'] = [asked('a')]
    r.notices.scan(ACTOR)
    r.box['pending_requests'] = []
    with r.adapter.store.lock(ACTOR):
        r.adapter.flush(ACTOR)
    assert not r.server.sent and not r.adapter.store.pending(chat_key('bot'))


def test_quoting_a_digest_points_to_portal(reminder):
    r = reminder
    digest_mode(r)
    r.box['pending_requests'] = [asked('a'), asked('b')]
    due(r)
    deliver(r, {'svr_id': str(r.server.server_id + 1)}, text='1')
    assert '请回 Portal 回答' in sent_text(r)
    assert not r.portal.delivered


def test_schema_upgrade_maps_on_to_each(telepus_schema):
    from management_portal.telepus.router_store import RouterStore
    store = RouterStore(telepus_schema)
    store.init_schema()
    with store.connect() as c:
        c.execute("INSERT INTO notification_preferences(portal_actor,category,enabled) VALUES('ET','question',TRUE)")
        c.execute("INSERT INTO notification_preferences(portal_actor,category,enabled) VALUES('BOB','question',FALSE)")
        c.execute("UPDATE meta SET value='12' WHERE key='schema_version'")
    upgraded = RouterStore(telepus_schema)
    upgraded.init_schema()
    assert upgraded.get_meta('schema_version') == str(SCHEMA_VERSION)
    notices = Notifications(upgraded)
    assert notices.settings_view('ET')['question'] == 'each'
    assert notices.settings_view('BOB')['question'] == 'off'
