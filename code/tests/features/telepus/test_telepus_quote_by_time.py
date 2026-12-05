"""Weixin quotes that identify the quoted message only by time (ET's client, 2026-11-28).

The quote has ``message_item`` with ``msg_id="0"``, ``type=0`` and the quoted
message's ``create_time_ms``/``update_time_ms``; no ``svr_id``, title or text.


:module: platform.core
"""
import pytest

from management_portal.features.telepus import weixin_quote
from management_portal.features.telepus.router_core import RouterCore
from management_portal.features.telepus.weixin_adapter import WeixinAdapter
from management_portal.features.telepus.weixin_quote import UNREADABLE, quote_id
from tests.support.telepus_weixin_test_support import bridge  # noqa: F401
from tests.support.telepus_bridge_support import ACTOR, FACADE, telepus_schema  # noqa: F401

T0 = 1_795_000_000_000


@pytest.fixture(autouse=True)
def diagnostic_events(bridge, monkeypatch):
    # Inspect the caller's diagnostic metadata without retaining chat data in the database.
    store = bridge[0].router.store
    store.diagnostics = []
    monkeypatch.setattr(store, "append_audit", lambda event, **fields:
                        store.diagnostics.append((event, fields.get("payload") or {})))


@pytest.fixture
def clock(monkeypatch):
    now = [T0]
    monkeypatch.setattr(weixin_quote, 'now_ms', lambda: now[0], raising=False)
    return now


def send(adapter, server, text, message_id, at_ms, quote=None):
    item = {'type': 1, 'text_item': {'text': text}}
    if quote is not None:
        item['ref_msg'] = quote
    server.messages = [dict(message_id=message_id, from_user_id='scanner', message_type=1, create_time_ms=at_ms,
                            context_token='test-context', item_list=[item])]
    adapter.poll_once(ACTOR)


def time_only(at_ms):
    """The shape recorded for ET's quote: no usable ID and no text."""
    return {'message_item': {'at_bot_username_list': [], 'button_item_list': [], 'create_time_ms': at_ms,
                             'is_completed': True, 'msg_id': '0', 'type': 0, 'update_time_ms': at_ms}}


def last_text(portal):
    return portal.delivered[-1][2]['content_parts'][0]['text']


def last_quote_audit(adapter):
    return next(payload for event, payload in reversed(adapter.router.store.diagnostics) if event == 'quote_received')


def test_zero_ids_are_not_ids(bridge):
    assert quote_id({'message_item': {'msg_id': '0'}}) == ''
    assert quote_id({'svr_id': 0, 'message_item': {'msg_id': ''}}) == ''
    assert quote_id({'svr_id': ' 12 '}) == '12'
    adapter, server, portal, _ = bridge
    send(adapter, server, 'question', 1, T0)
    send(adapter, server, 'follow up', 2, T0 + 60_000, time_only(T0 + 30_000))
    with adapter.router.store.connect() as c:
        assert not c.execute("SELECT 1 FROM platform_message_ids WHERE external_id='0'").fetchone()
    audit = last_quote_audit(adapter)
    assert audit['has_id'] is False and audit['id_valid'] is False and audit['matched_by'] == 'none'


def test_time_matches_portal_linked_reply(bridge, clock):
    adapter, server, portal, _ = bridge
    send(adapter, server, 'hello', 1, T0)
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'reply', 'Portal reply text')
    clock[0] = T0 + 5_000
    adapter.refresh(ACTOR)
    send(adapter, server, '这是什么', 2, T0 + 60_000, time_only(T0 + 5_800))
    assert portal.delivered[-1][2]['quote'] == {'message_id': 'reply'}
    assert last_text(portal) == '这是什么'
    audit = last_quote_audit(adapter)
    assert audit['matched_by'] == 'time' and audit['time_delta_ms'] == -800 and audit['time_source'] == 'record' and audit['quote_time_ms'] == T0 + 5_800


def test_time_matches_local_command_reply_and_own_text_after_restart(bridge, clock):
    adapter, server, portal, _ = bridge
    clock[0] = T0 + 1_000
    send(adapter, server, '/help', 1, T0)  # local command and local reply; no Portal copy
    # A publish restarts the router: a new adapter over the same bridge database.
    restarted = WeixinAdapter(RouterCore(store=adapter.router.store, portal=portal), client_factory=getattr(adapter, '_client_factory', adapter.client_factory))
    send(restarted, server, '这是什么', 2, T0 + 60_000, time_only(T0 + 1_200))
    text = last_text(portal)
    assert 'quote' not in portal.delivered[-1][2]
    assert text.startswith('> ') and '/notify' in text and text.endswith('\n\n这是什么')
    send(restarted, server, '那这个呢', 3, T0 + 90_000, time_only(T0 - 400))
    assert last_text(portal) == '> /help\n\n那这个呢'
    audit = last_quote_audit(restarted)
    assert audit['matched_by'] == 'time' and audit['text_source'] == 'record' and '/help' not in str(audit)


def test_time_outside_tolerance_or_tied_gives_placeholder(bridge, clock):
    adapter, server, portal, _ = bridge
    send(adapter, server, 'first', 1, T0)
    send(adapter, server, 'second', 2, T0 + 2_000)
    send(adapter, server, '这是什么', 3, T0 + 60_000, time_only(T0 + 1_000))  # equally close to both
    assert last_text(portal) == '> ' + UNREADABLE + '\n\n这是什么'
    send(adapter, server, '这是什么', 4, T0 + 90_000, time_only(T0 + 5_500))  # 3.5 s from the nearest
    assert last_text(portal) == '> ' + UNREADABLE + '\n\n这是什么'
    assert last_quote_audit(adapter)['matched_by'] == 'none'


def test_record_is_pruned_after_seven_days(bridge):
    adapter, server, portal, _ = bridge
    send(adapter, server, '/where', 1, T0)
    with adapter.router.store.connect() as c:
        assert c.execute('SELECT count(*) FROM platform_message_ids WHERE at_ms IS NOT NULL').fetchone()[0] >= 2
        c.execute("UPDATE platform_message_ids SET quote_created_at=CURRENT_TIMESTAMP - INTERVAL '8 days'")
    assert adapter.quotes.prune() >= 2
    with adapter.router.store.connect() as c:
        assert c.execute('SELECT count(*) FROM platform_message_ids WHERE at_ms IS NOT NULL').fetchone()[0] == 0


# ET, 2026-11-28 22:46 HKT: the quote gives 14:25:43.000 (whole seconds); the
# quoted facade reply predates weixin_messages and has only its message link,
# written at 14:25:42.
ET_QUOTE_MS = 1794983143000
ET_LINK_AT = '2026-11-18T14:25:42+08:00'


def link(adapter, local_id, message_id, at=ET_LINK_AT, resident=FACADE):
    with adapter.router.store.connect() as c:
        c.execute("INSERT INTO message_links(chat_id,telegram_message_id,resident_id,message_id,created_at,excerpt) "
                  "VALUES(?,?,?,?,?,'')", ('weixin:bot', local_id, resident, message_id, at))


def test_old_linked_reply_matches_by_link_time(bridge):
    adapter, server, portal, _ = bridge
    link(adapter, 244, 'msg_old_reply')
    send(adapter, server, '这是什么', 1, ET_QUOTE_MS + 3_600_000 * 24 * 10, time_only(ET_QUOTE_MS))
    assert portal.delivered[-1][2]['quote'] == {'message_id': 'msg_old_reply'}
    assert last_text(portal) == '这是什么'
    audit = last_quote_audit(adapter)
    assert audit['matched_by'] == 'time' and audit['time_source'] == 'link' and audit['time_delta_ms'] == -1000


def test_link_segments_of_one_reply_count_as_one_and_different_replies_tie(bridge):
    adapter, server, portal, _ = bridge
    link(adapter, 244, 'msg_old_reply')
    link(adapter, 245, 'msg_old_reply')  # second segment, same second
    send(adapter, server, '这是什么', 1, ET_QUOTE_MS + 864_000_000, time_only(ET_QUOTE_MS))
    assert portal.delivered[-1][2]['quote'] == {'message_id': 'msg_old_reply'}
    link(adapter, 246, 'msg_other_reply')
    send(adapter, server, '这是什么', 2, ET_QUOTE_MS + 864_100_000, time_only(ET_QUOTE_MS))
    assert 'quote' not in portal.delivered[-1][2]
    assert last_text(portal) == '> ' + UNREADABLE + '\n\n这是什么'


def test_link_window_is_five_seconds_before_and_three_after(bridge):
    adapter, server, portal, _ = bridge
    link(adapter, 244, 'msg_too_early', at='2026-11-18T14:25:37+08:00')  # -6 s
    link(adapter, 245, 'msg_too_late', at='2026-11-18T14:25:47+08:00')   # +4 s
    send(adapter, server, '这是什么', 1, ET_QUOTE_MS + 864_000_000, time_only(ET_QUOTE_MS))
    assert last_text(portal) == '> ' + UNREADABLE + '\n\n这是什么'


def test_record_segments_and_whole_second_quotes(bridge, clock):
    adapter, server, portal, _ = bridge
    send(adapter, server, 'hello', 1, T0)
    # One Portal reply sent in two segments, 400 ms apart, within the same second.
    portal.answer(FACADE, portal.delivered[0][2]['message_id'], 'reply', 'x' * 5000)
    clock[0] = T0 + 10_200
    adapter.refresh(ACTOR)
    clock[0] = T0 + 10_600
    adapter.flush(ACTOR, manual=True)
    with adapter.router.store.connect() as c:
        assert c.execute("SELECT count(*) FROM platform_message_ids w JOIN message_links l ON l.chat_id=w.chat_id "
                         "AND l.telegram_message_id=w.id WHERE l.message_id='reply'").fetchone()[0] == 2
    send(adapter, server, '这是什么', 2, T0 + 60_000, time_only(T0 + 10_000))
    assert portal.delivered[-1][2]['quote'] == {'message_id': 'reply'}
    audit = last_quote_audit(adapter)
    assert audit['time_source'] == 'record' and audit['time_delta_ms'] == 0
