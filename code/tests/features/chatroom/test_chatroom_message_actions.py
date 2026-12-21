"""Current message versions, reactions and full-history search share Chatroom state.

:module: platform.core
"""
import pytest

from management_portal.features.chatroom import backend as rooms
from management_portal.features.chatroom import store as chatroom_store
from tests.support.chatroom_backend_test_support import lineage, text, ALICE, BOB, DAVE, HELPER, REVIEWER  # noqa: F401


def test_edits_are_owned_versioned_and_do_not_repeat_mentions(lineage, monkeypatch):
    """只有作者能按版本编辑 Chatroom 消息，编辑后不重新投递或提醒 @ 对象"""
    room = rooms.create_chatroom(ALICE, [BOB, DAVE])["chatroom_id"]
    original = rooms.post_message(ALICE, room, text(f"旧正文 @bob @{HELPER}"))["message"]
    assert original["can_edit"] and original["can_retract"] and not original["reactions"]
    before = rooms.get_chatroom(BOB, room)
    other_view = next(m for m in rooms.list_messages(BOB, room)["messages"] if m["message_id"] == original["message_id"])
    assert not other_view["can_edit"] and not other_view["can_retract"]
    cursor = rooms.list_messages(BOB, room)["change_cursor"]
    with pytest.raises(PermissionError):
        rooms.edit_message(BOB, room, original["message_id"], "冒充", expected_version=original["version"])
    edited = rooms.edit_message(ALICE, room, original["message_id"], f"新正文 @dave @{REVIEWER}", expected_version=original["version"])["message"]
    assert edited["ordinal"] == original["ordinal"] and edited["edited_at"]
    assert edited["version"] != original["version"]
    with pytest.raises(ValueError, match="已被修改"):
        rooms.edit_message(ALICE, room, original["message_id"], "过期编辑", expected_version=original["version"])
    assert len(lineage.deliveries()) == 1
    assert rooms.get_chatroom(BOB, room)["unread_count"] == before["unread_count"]
    assert not rooms.get_chatroom(BOB, room)["unread_mentions"]
    assert not rooms.get_chatroom(DAVE, room)["unread_mentions"]
    ancestors = rooms._agent_data().chat_message_ancestors(edited["version"], original["message_id"])
    assert any(rooms._message_text(m) == rooms._message_text(original) for m in ancestors)
    changes = rooms.list_messages(BOB, room, after=original["ordinal"], change_cursor=cursor)
    assert not changes["messages"] and changes["updated_messages"][0]["version"] == edited["version"]
    assert not changes["updated_messages"][0]["can_edit"]
    assert not rooms.search_messages(BOB, room, "旧正文")["messages"]
    assert rooms.search_messages(BOB, room, "新正文")["messages"][0]["message_id"] == original["message_id"]


    # With PAR disabled the operator can edit, without becoming the author.
    from management_portal import permission_system
    monkeypatch.setattr(permission_system, "enforcement_enabled", lambda: False)
    current = next(m for m in rooms.list_messages(BOB, room)["messages"] if m["message_id"] == original["message_id"])
    assert current["can_edit"] and current["can_retract"]
    changed = rooms.edit_message(BOB, room, original["message_id"], "共同编辑", expected_version=current["version"])
    assert changed["message"]["author_id"] == original["author_id"]


def test_page_quotes_and_changes_share_the_current_room_snapshot(lineage, monkeypatch):
    """同页引用和增量更新共用消息与表情，页外来源仍按当前聊天室查找。"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    original = rooms.post_message(ALICE, room, text("版本一"))["message"]
    quote = {"message_id": original["message_id"]}
    reply = rooms.post_message(BOB, room, text("收到"), quote=quote)["message"]
    cursor = rooms.list_messages(BOB, room)["change_cursor"]
    rooms.react_message(BOB, room, reply["message_id"], "✅", active=True)

    store = rooms._agent_data()
    lookups, batches = [], []
    read, ordinal, reactions = store.chat_message, store.chat_message_ordinal, chatroom_store.reactions

    def lookup(room_id, message_id):
        lookups.append((room_id, message_id))
        return read(room_id, message_id)

    def position(room_id, message_id):
        lookups.append((room_id, message_id))
        return ordinal(room_id, message_id)

    def read_reactions(room_id, ids):
        batches.append(list(ids))
        return reactions(room_id, ids)

    monkeypatch.setattr(store, "chat_message", lookup)
    monkeypatch.setattr(store, "chat_message_ordinal", position)
    monkeypatch.setattr(chatroom_store, "reactions", read_reactions)
    page = rooms.list_messages(BOB, room, change_cursor=cursor)
    assert page["updated_messages"] == [page["messages"][-1]]
    assert page["updated_messages"][0]["quote"]["text"] == "版本一"
    assert page["updated_messages"][0]["reactions"][0]["active"]
    assert lookups == []
    assert batches == [[message["message_id"] for message in page["messages"]]]

    last = rooms.list_messages(BOB, room, limit=1, change_cursor=cursor)
    assert last["updated_messages"] == [last["messages"][0]]
    assert lookups == [(room, original["message_id"])]


def test_retraction_hides_body_attachments_quotes_and_reactions(lineage):
    """只有作者能撤回消息，撤回后隐藏正文、附件、引用文字和表情回应"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    lineage.uploads['upload_aa'] = {'ready': True, 'file_name': '方案.pdf', 'media_type': 'application/pdf', 'size': 8}
    original = rooms.post_message(ALICE, room, [*text('重要正文'), {'type': 'file', 'upload_id': 'upload_aa'}])["message"]
    edited = rooms.edit_message(ALICE, room, original['message_id'], '修改正文', expected_version=original['version'])['message']
    assert edited['content_parts'][1]['upload_id'] == 'upload_aa'
    quoted = rooms.post_message(BOB, room, text('收到'), quote={'message_id': original['message_id']})['message']
    assert quoted['quote']['text'] == '修改正文\n[文件] 方案.pdf'
    rooms.react_message(BOB, room, original['message_id'], '👍', active=True)
    with pytest.raises(PermissionError):
        rooms.retract_message(BOB, room, original['message_id'], expected_version=edited['version'])
    result = rooms.retract_message(ALICE, room, original['message_id'], expected_version=edited['version'])['message']
    assert result['retracted_at'] and result['content_parts'] == [] and not result['reactions']
    assert result['ordinal'] == original['ordinal']
    current = {m['message_id']: m for m in rooms.list_messages(BOB, room)['messages']}
    assert current[quoted['message_id']]['quote']['text'] == '这条消息已撤回'
    assert not current[result['message_id']]['can_edit']
    assert not rooms.search_messages(BOB, room, '方案.pdf')['messages']
    with pytest.raises(ValueError, match='已经撤回'):
        rooms.edit_message(ALICE, room, original['message_id'], '复活', expected_version=result['version'])
    with pytest.raises(ValueError, match='不能添加'):
        rooms.react_message(BOB, room, original['message_id'], '👍', active=True)
    rooms.retract_message(BOB, room, quoted['message_id'], expected_version=quoted['version'])
    assert rooms.get_chatroom(ALICE, room)['last_message']['preview'] == '[消息已撤回]'


def test_input_history_recovers_own_text_but_masks_retracted_quote_sources(lineage):
    """输入历史可恢复自己的原文，引用仍按来源的当前撤回状态遮蔽。"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    source = rooms.post_message(ALICE, room, text("引用时的正文"))["message"]
    reply = rooms.post_message(BOB, room, text("自己的回复"), quote={"message_id": source["message_id"]})["message"]
    edited = rooms.edit_message(ALICE, room, source["message_id"], "编辑后的正文", expected_version=source["version"])["message"]
    assert rooms.input_history(BOB, room)["messages"][0]["quote"]["text"] == "引用时的正文"
    rooms.retract_message(ALICE, room, source["message_id"], expected_version=edited["version"])
    assert rooms.input_history(BOB, room)["messages"][0]["quote"]["text"] == "这条消息已撤回"
    rooms.retract_message(BOB, room, reply["message_id"], expected_version=reply["version"])
    recovered = rooms.input_history(BOB, room)["messages"][0]
    assert rooms._message_text(recovered) == "自己的回复"
    assert recovered["quote"]["text"] == "这条消息已撤回"


def test_new_reply_cannot_quote_an_already_retracted_message(lineage):
    """撤回占位没有可引用内容，发送者不能再使用旧草稿引用它。"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    source = rooms.post_message(ALICE, room, text("已失效"))["message"]
    rooms.retract_message(ALICE, room, source["message_id"], expected_version=source["version"])
    before = rooms.list_messages(BOB, room)["messages"]
    with pytest.raises(ValueError, match="没有可引用"):
        rooms.post_message(BOB, room, text("回复"), quote={"message_id": source["message_id"]})
    assert rooms.list_messages(BOB, room)["messages"] == before


def test_reactions_are_per_actor_idempotent_and_leave_unread_unchanged(lineage):
    """表情回应按用户记录且重复添加无变化，不改变未读数和消息版本"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    original = rooms.post_message(ALICE, room, text('完成'))['message']
    before = rooms.get_chatroom(BOB, room)['unread_count']
    rooms.react_message(ALICE, room, original['message_id'], '✅', active=True)
    rooms.react_message(BOB, room, original['message_id'], '✅', active=True)
    cursor = rooms.list_messages(BOB, room)['change_cursor']
    duplicate = rooms.react_message(BOB, room, original['message_id'], '✅', active=True)['message']
    assert duplicate['reactions'] == [{'emoji': '✅', 'users': [ALICE, BOB], 'count': 2, 'active': True}]
    assert rooms.list_messages(BOB, room)['change_cursor'] == cursor
    removed = rooms.react_message(BOB, room, original['message_id'], '✅', active=False)['message']
    assert removed['reactions'][0]['users'] == [ALICE] and not removed['reactions'][0]['active']
    assert rooms.get_chatroom(BOB, room)['unread_count'] == before
    assert removed['version'] == original['version']
    with pytest.raises(ValueError):
        rooms.react_message(BOB, room, original['message_id'], '<script>', active=True)


def test_search_reads_all_pages_with_literal_matches_and_room_isolation(lineage, monkeypatch):
    """Chatroom 搜索按字面忽略大小写匹配并翻完所有分页，只搜本 Chatroom"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    other = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    first = rooms.post_message(ALICE, room, text('Old [中文] Match'))['message']
    for n in range(7):
        rooms.post_message(BOB, room, text(f'无关 {n}'))
    last = rooms.post_message(BOB, room, text('New [中文] MATCH'))['message']
    rooms.post_message(ALICE, other, text('[中文] match 私聊'))
    monkeypatch.setattr(rooms, 'MAX_PAGE_SIZE', 3)
    monkeypatch.setattr(rooms._agent_data().chat, "_decorate",
                        lambda *_: pytest.fail("Chatroom does not use execution annotations"))
    page = rooms.search_messages(ALICE, room, '[中文] match', limit=1)
    assert [m['message_id'] for m in page['messages']] == [last['message_id']]
    page2 = rooms.search_messages(ALICE, room, '[中文] match', before=page['next_before'], limit=1)
    assert [m['message_id'] for m in page2['messages']] == [first['message_id']]
    assert not page2['next_before']
    assert rooms._agent_data().chat_message(other, first['message_id']) is None
    assert rooms.list_messages(ALICE, room, before=str(first['ordinal'] + 1))['messages'][-1]['message_id'] == first['message_id']


def test_search_length_limit_applies_to_input_before_casefold(lineage):
    room = rooms.create_chatroom(ALICE, [BOB])['chatroom_id']
    query = 'a' * 194 + 'Straße'
    sent = rooms.post_message(ALICE, room, text(query.upper()))['message']
    result = rooms.search_messages(BOB, room, query)
    assert [row['message_id'] for row in result['messages']] == [sent['message_id']]
    with pytest.raises(ValueError, match='200'):
        rooms.search_messages(BOB, room, query + 'x')
    with pytest.raises(ValueError):
        rooms.search_messages(BOB, room, '   ')


def test_chatroom_input_history_and_search_page_with_cursor(lineage):
    """ListChatroomInputHistory 与 SearchChatroomMessages 在 Web 执行，用 cursor 翻页，只在还有更多时返回 next_cursor"""
    from types import SimpleNamespace

    from management_portal.features.chatroom import web_isa as chatroom_web_isa; from management_portal.web import web_isa
    from management_portal.hatg.catalog import instruction_catalog

    room = rooms.create_chatroom(ALICE, [BOB])['chatroom_id']
    for n in range(3):
        rooms.post_message(ALICE, room, text(f'输入 {n} match'))
    rooms.post_message(BOB, room, text('别人的 match'))
    call = lambda arguments: SimpleNamespace(caller=ALICE, argument=arguments.get)  # noqa: E731
    bodies = lambda page: [rooms._message_text(m) for m in page['messages']]  # noqa: E731
    catalog = instruction_catalog()
    handlers = web_isa.binding().handlers
    for name, handler in (('ListChatroomInputHistory', chatroom_web_isa.list_chatroom_input_history),
                          ('SearchChatroomMessages', chatroom_web_isa.search_chatroom_messages)):
        assert catalog[name].owner_for({'chatroom_id': room}) == 'web'
        assert handlers[name] is handler

    newest = chatroom_web_isa.list_chatroom_input_history(call({'chatroom_id': room, 'limit': 2}))
    assert bodies(newest) == ['输入 2 match', '输入 1 match'] and newest['next_cursor']
    rest = chatroom_web_isa.list_chatroom_input_history(call({'chatroom_id': room, 'cursor': newest['next_cursor'], 'limit': 2}))
    assert bodies(rest) == ['输入 0 match'] and 'next_cursor' not in rest

    found = chatroom_web_isa.search_chatroom_messages(call({'chatroom_id': room, 'query': 'MATCH', 'limit': 3}))
    assert bodies(found) == ['别人的 match', '输入 2 match', '输入 1 match'] and found['next_cursor']
    older = chatroom_web_isa.search_chatroom_messages(call({'chatroom_id': room, 'query': 'MATCH', 'cursor': found['next_cursor'], 'limit': 3}))
    assert bodies(older) == ['输入 0 match'] and 'next_cursor' not in older
    assert 'next_before' not in found and 'next_before' not in newest

    page = chatroom_web_isa.list_chatroom_messages(call({'chatroom_id': room, 'limit': 2}))
    assert page['next_cursor'] and 'next_before' not in page
    earlier = chatroom_web_isa.list_chatroom_messages(call({'chatroom_id': room, 'cursor': page['next_cursor'], 'limit': 10}))
    everything = chatroom_web_isa.list_chatroom_messages(call({'chatroom_id': room, 'limit': 10}))['messages']
    assert [m['message_id'] for m in earlier['messages'] + page['messages']] == [m['message_id'] for m in everything]
    assert 'next_cursor' not in earlier


@pytest.mark.parametrize('legacy_intent', [False, True])
def test_pending_delivery_keeps_accepted_version_after_edit_and_retraction(lineage, monkeypatch, legacy_intent):
    """待投递的 @ 意图在消息编辑和撤回后仍按接收时的版本发给原 Resident"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    deliver = rooms._deliver
    monkeypatch.setattr(rooms, '_deliver', lambda *_: None)
    original = rooms.post_message(ALICE, room, text(f'@{HELPER} 原任务'))['message']
    if legacy_intent:
        with rooms._Transaction(room) as records:
            records[room]['deliveries'][0].pop('trigger_segment_id')
    edited = rooms.edit_message(ALICE, room, original['message_id'], f'@{REVIEWER} 新任务', expected_version=original['version'])['message']
    rooms.retract_message(ALICE, room, original['message_id'], expected_version=edited['version'])
    delivery = rooms._store().get(room)['deliveries'][0]
    deliver(room, delivery['id'])
    assert len(lineage.deliveries()) == 1
    body = lineage.deliveries()[0][1]['message']['content_parts'][0]['text']
    assert '原任务' in body and '新任务' not in body
    assert lineage.deliveries()[0][1]['resident_id'] == HELPER


def test_message_change_failure_rolls_back_current_version(lineage):
    """记录消息变更失败时编辑回滚，消息保持原版本"""
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    original = rooms.post_message(ALICE, room, text('原文'))['message']
    from psycopg import errors, sql
    from management_common.state import changes

    with chatroom_store.database().database.transaction() as connection:
        connection.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT reject_edit "
                                   "CHECK (stream <> 'chatroom' OR key <> {})")
                           .format(changes.qualified("changes"), sql.Literal(original["message_id"])))
    with pytest.raises(errors.CheckViolation):
        rooms.edit_message(ALICE, room, original['message_id'], '不应保存', expected_version=original['version'])
    assert rooms._agent_data().chat_message(room, original['message_id'])['segment_id'] == original['version']


def test_retraction_failure_rolls_back_reactions_feed_and_room_summary(lineage, monkeypatch):
    """撤回中途失败时表情回应、变更游标和 Chatroom 摘要全部回滚"""
    room = rooms.create_chatroom(ALICE, [BOB])['chatroom_id']
    original = rooms.post_message(ALICE, room, text('保留正文'))['message']
    rooms.react_message(BOB, room, original['message_id'], '❤️', active=True)
    cursor = rooms.list_messages(BOB, room)['change_cursor']
    save = chatroom_store.ChatroomState.save
    def fail_after_save(self, chatroom_id, value, previous, **kwargs):
        save(self, chatroom_id, value, previous, **kwargs)
        raise RuntimeError('metadata failure')
    monkeypatch.setattr(chatroom_store.ChatroomState, 'save', fail_after_save)
    with pytest.raises(RuntimeError):
        rooms.retract_message(ALICE, room, original['message_id'], expected_version=original['version'])
    monkeypatch.setattr(chatroom_store.ChatroomState, 'save', save)
    current = rooms.list_messages(BOB, room)
    message = next(m for m in current['messages'] if m['message_id'] == original['message_id'])
    assert message['version'] == original['version']
    assert message['reactions'][0]['emoji'] == '❤️'
    assert current['change_cursor'] == cursor
    assert rooms.get_chatroom(BOB, room)['last_message']['preview'] == '保留正文'


def test_room_views_read_only_their_viewer_and_needed_intents(lineage, monkeypatch):
    room = rooms.create_chatroom(ALICE, [BOB, DAVE])["chatroom_id"]
    other = rooms.create_chatroom(ALICE, [DAVE])["chatroom_id"]
    monkeypatch.setattr(rooms, "_deliver", lambda *_: None)
    rooms.post_message(ALICE, room, text(f"@bob @{HELPER}"))
    rooms.post_message(ALICE, other, text(f"@dave @{REVIEWER}"))
    read = chatroom_store.conversation_receipt_store.viewer_positions
    reads = []

    def positions(conn, keys, actor=None):
        reads.append((keys, actor))
        return read(conn, keys, actor)

    monkeypatch.setattr(chatroom_store.conversation_receipt_store, "viewer_positions", positions)
    selected, = rooms._store().list(actor=BOB)
    assert selected["chatroom_id"] == room and not selected["deliveries"]
    assert set(selected["read_through"]) == {BOB.casefold()}
    listed, = rooms.list_chatrooms(BOB)
    assert listed["unread_mention_count"] == 1
    assert rooms.inbox_entries(BOB)[0]["unread_count"] == listed["unread_count"] > 0
    assert rooms.get_chatroom(BOB, room)["active_deliveries"][0]["resident_id"] == HELPER
    assert reads == [(["chatroom:" + room], BOB)] * 4
    assert rooms.resource_summary(room)["members"] == selected["members"]
    assert rooms.in_mailbox(room, BOB) and not rooms.in_mailbox(other, BOB)
    assert rooms.list_messages(BOB, room)["messages"]
    assert rooms.search_messages(BOB, room, "@bob")["messages"]
    assert len(reads) == 4


def test_permissions_read_one_bridge_snapshot_for_all_rooms(lineage, monkeypatch):
    from management_portal.features.telepus import configuration

    first, second = [rooms.create_chatroom(ALICE, [BOB])["chatroom_id"] for _ in range(2)]
    calls = []

    def snapshot():
        calls.append(1)
        return {"groups": {"policies": {"a": {"authorized": True, "bridge": HELPER},
                                       "b": {"authorized": False, "bridge": REVIEWER}},
                           "chatrooms": {"a": first, "b": second}}}

    monkeypatch.setattr(configuration, "snapshot", snapshot)
    for read_only in (False, True):
        calls.clear()
        records = {item["resource_id"]: item["members"] for item in rooms.resource_records(read_only=read_only)}
        assert HELPER in records[first] and HELPER not in records[second]
        assert REVIEWER not in records[second] and len(calls) == 1


def test_post_and_edit_keep_open_calls_and_evict_only_old_completed_calls(lineage, monkeypatch):
    room = rooms.create_chatroom(ALICE, [BOB])["chatroom_id"]
    monkeypatch.setattr(rooms, "DELIVERY_HISTORY_LIMIT", 2)
    monkeypatch.setattr(rooms, "_deliver", lambda *_: None)
    for num in range(2):
        rooms.post_message(ALICE, room, text(f"@{HELPER} {num}"))
    with rooms._Transaction(room) as records:
        first, second = records[room]["deliveries"]
        first["status"] = "replied"
    last = rooms.post_message(ALICE, room, text(f"@{REVIEWER} next"))["message"]
    rooms.edit_message(ALICE, room, last["message_id"], "edited", expected_version=last["version"])
    remaining, new = rooms._store().get(room)["deliveries"]
    assert remaining == second and new["trigger_segment_id"] == last["version"]
    rooms.post_message(ALICE, room, text(f"@{REVIEWER} overflow"))
    assert len(rooms._store().get(room)["deliveries"]) == 3
