"""Exercise both data paths without sending to Telegram."""
import json
from unittest.mock import Mock
from management_portal.features.chatroom import backend
from management_portal.features.telepus import telegram_room as mirror, telegram_support as group
from management_portal.features.telepus import group_support, outbound_tasks as out
from management_portal.features.telepus.telegram_adapter import TelegramAdapter
from management_portal.features.telepus.router_core import RouterCore
from tests.support.telepus_bridge_support import claim_and_run, telepus_schema
from tests.support.chatroom_backend_test_support import lineage, text, ALICE, BOB, HELPER

CHAT = -1000000000111
BRIDGE = "resident_222222222222"


def configure(monkeypatch, room):
    cfg = dict(username='demo_bot', bot_id=33, bridge=BRIDGE, resident="resident_111111111111",
               settings_revision='v', group_ids=[CHAT], chatrooms={str(CHAT):room})
    for module in (group_support, mirror):
        monkeypatch.setattr(module, "setting", lambda key: cfg)
    return cfg


def test_round_trip(lineage, telepus_schema, monkeypatch):
    room = backend.create_chatroom(ALICE, [BOB])["chatroom_id"]
    adapter = TelegramAdapter(RouterCore(schema=telepus_schema))
    cfg = configure(monkeypatch, room)
    tg = Mock()
    tg.get_me.return_value = {"result":{"id":33}}
    monkeypatch.setattr(mirror,"TelegramClient",lambda:tg)
    from management_portal.hatg import routing

    def execute(request, context):
        assert context.caller == BRIDGE and not context.channel
        assert request["instruction"] == "CreateChatroomMessage"
        assert request["idempotency_key"].startswith("telegram-room:")
        assert not backend.post_message(context.caller, **request["arguments"])["deliveries"]

    monkeypatch.setattr(routing, "execute_or_raise", execute)
    attack = 'hello\n```\n@全员 @'+BOB
    assert not backend._mention_text(text(mirror.quote(CHAT, 0, "张三", attack+" @"+HELPER)))
    msg = {"chat":{"id":CHAT,"type":"supergroup"},"message_id":123,"text":attack,
           "from":{"first_name":"张三","id":1,"is_bot":False}}
    assert adapter.handle_update({"update_id":33,"message":msg})["status"] == "ignored"
    def rows():
        with adapter.router.store.connect() as c:
            return c.execute(f"SELECT task_id, payload FROM {out.table()} WHERE kind=? AND subject=?",
                             (out.ROOM,room)).fetchall()
    def advance(task_id):
        def run(job):
            assert mirror.run(task_id,job["payload"]) is None
        claim_and_run(out.ROOM,task_id,run)
    inbound, = rows()
    advance(inbound['task_id'])
    assert len(rows()) == 1
    assert not tg.call.called
    history = mirror.context(lambda name,**kw:backend.list_messages(ALICE,**kw),cfg,
                             dict(chat_id=CHAT,room=room,topic=None))
    assert len(history)==1 and "张三" in history[0] and attack in history[0]
    page = backend.list_messages(ALICE, room)
    imported = page["messages"][-1]
    source = imported["external_source"]
    assert imported["author_id"] == BRIDGE
    assert source["sender"] == "张三" and source["body"] == attack
    assert source["id"] == f"telegram:{CHAT}"
    assert backend.get_chatroom(ALICE, room)["last_message"]["author_id"] == source["name"]
    assert not mirror.context(lambda *args, **kw: page, cfg, dict(chat_id=CHAT, room=room, topic=None, message_id=123))
    backend.post_message(BOB,room,text("您好"),quote={"message_id": imported["message_id"]})
    assert backend.list_messages(ALICE, room)["messages"][-1]["quote"]["author_id"] == source["name"]
    outgoing, = [r for r in rows() if r['payload']['direction']=='out']
    advance(outgoing['task_id'])
    sent=tg.call.call_args.args[1]
    assert sent["chat_id"]==CHAT and BOB in sent["text"] and sent["text"].endswith("您好")

    page = backend.list_messages(ALICE, room)
    payload = dict(chat_id=CHAT, room=room, topic=None, message_id=124)
    def history_at(cutoff):
        return mirror.context(lambda *a, **kw: page, cfg, payload, before=cutoff)
    assert len(history_at("2000-01-01T00:00:00Z")) == 1
    public = history_at("2100-01-01T00:00:00Z")
    assert len(public) == 2 and public[-1].endswith("您好") and BOB in public[-1]
    payload["topic"] = 9
    assert not history_at("2100-01-01T00:00:00Z")
    payload["topic"] = None
    page["messages"][-1]["retracted_at"] = "now"
    assert len(history_at("2100-01-01T00:00:00Z")) == 1
    backend.post_message(BOB, room, text("未发送的内容"))
    page = backend.list_messages(ALICE, room)
    assert history_at("2100-01-01T00:00:00Z") == public


def test_duty_display_is_not_the_telegram_sender(lineage, telepus_schema, monkeypatch):
    room = backend.create_chatroom(ALICE, [BOB])["chatroom_id"]
    cfg = configure(monkeypatch, room)
    reply = mirror.quote(CHAT, None, "Portal 值守", "公开答复", mid=137, speaker="bot")
    assert not mirror.external_source(room, BOB, reply)
    assert not mirror.external_source("chatroom_000000000000", BRIDGE, reply)
    for nickname in ("Portal 值守", "[137:bot] · Portal 值守", "Telepus · 开源群聊值守"):
        body = mirror.quote(CHAT, None, nickname, "外部发言", mid=136, speaker="a" * 12)
        assert mirror.external_source(room, BRIDGE, body)["id"] == f"telegram:{CHAT}"
    legacy = mirror.quote(CHAT, None, "[137:bot] · Portal 值守", "老记录")
    assert mirror.external_source(room, BRIDGE, legacy)["id"] == f"telegram:{CHAT}"
    backend.post_message(BRIDGE, room, text(reply))
    msg = backend.list_messages(ALICE, room)["messages"][-1]
    origin = msg["external_source"]
    assert msg["author_id"] == BRIDGE
    assert origin["kind"] == "resident" and origin["id"] == cfg["resident"]
    assert origin["body"] == "公开答复"
    last = backend.get_chatroom(ALICE, room)["last_message"]
    assert last["author_id"] == origin["name"] and last["preview"] == "公开答复"
    backend.post_message(ALICE, room, text("收到"), quote={"message_id": msg["message_id"]})
    quote = backend.list_messages(BOB, room)["messages"][-1]["quote"]
    assert quote["author_id"] == origin["name"] and quote["text"] == "公开答复"


def test_isolated_history(monkeypatch):
    room = "chatroom_123456789abc"
    cfg = configure(monkeypatch, room)
    assert group_support.split_result('{"kind":"history","answer":"","review":null}') == ("",None)
    page = {"messages":[dict(author_id=BRIDGE,content_parts=text(mirror.quote(CHAT,4,"王","别的话题"))),
                        dict(author_id=ALICE,content_parts=text("内部发言"))]}
    assert mirror.context(lambda name,**kw:page,cfg,dict(chat_id=CHAT,room=room,topic=5)) == []


def test_history_is_requested_once(telepus_schema, monkeypatch):
    room = "chatroom_123456789abc"
    cfg = configure(monkeypatch, room)
    store = RouterCore(schema=telepus_schema).store
    store.init_schema()
    client = Mock()
    client.get_me.return_value = {"result":{"id":33,"username":"demo_bot"}}
    portal = Mock()
    progress = {}
    data = dict(question="上文？",history_available=True)
    job = dict(subject=group.route_key(cfg,CHAT),actor=BRIDGE, task_id="a"*32,
               attempts=1, progress=progress, payload=dict(chat_id=CHAT,topic=5,room=room,notice="",
                   message_id=122, data=data))
    sent = []
    def submit(call, target, mid, prompt, revision):
        sent.append((mid, prompt))
        return True
    def mark(*args, **kwargs):
        progress.update(kwargs["merge"]["progress"])
        return True
    monkeypatch.setattr(out.tasks,"record",mark)
    monkeypatch.setattr(group_support,"submit",submit)
    monkeypatch.setattr(group_support,"observe",lambda *args:("",None))
    query = Mock(return_value=["仅在追问时可见"])
    monkeypatch.setattr(mirror,"context",query)
    assert group.advance(store,job,client,portal)==2
    assert sent[0][0]!=sent[1][0]
    assert "仅在追问时可见" not in sent[0][1] and "仅在追问时可见" in sent[1][1]
    monkeypatch.setattr(out,"transition",Mock())
    monkeypatch.setattr(mirror,"archive",Mock())
    group.advance(store,job,client,portal)
    assert len(sent)==2 and query.call_count==1 and client.call.call_count==1

def test_private_channel_preserved(monkeypatch):
    from management_portal.hatg import routing
    monkeypatch.setattr(routing, "execute_or_raise", lambda request, ctx: ctx.channel)
    assert mirror.PortalClient().call(ALICE, "ListChatroomMessages", {}) == "telegram"


def test_bridge_identity_and_entities(monkeypatch):
    room = "chatroom_123456789abc"
    configure(monkeypatch, room)
    old = mirror.quote(CHAT, None, "A", "old")
    assert mirror.external_source(room, BRIDGE, old)["body"] == "old"
    assert not mirror.external_source(room, ALICE, old)
    assert not mirror.external_source("chatroom_000000000000", BRIDGE, old)
    records = [dict(author_id=BRIDGE, content_parts=text(mirror.quote(
        CHAT, None, "同名", "测试", mid=idx, speaker=who))) for idx, who in enumerate(
            ("a" * 12, "b" * 12, "a" * 12), 1)]
    history = mirror.context(lambda *args, **kw: {"messages": records}, group.policy(CHAT),
                             dict(chat_id=CHAT, room=room, topic=None, sender="a" * 32, message_id=3))
    assert [entry.split(" · ")[0] for entry in history] == ["本人", "其他成员"]
    params = mirror.telegram_text("😀甲", "<b>test</b>")
    italic, bold = json.loads(params["entities"])
    assert italic["type"] == "italic" and bold["type"] == "bold"
    assert bold["offset"] == italic["length"] and bold["length"] == 3
    assert params["text"].endswith("\n\n<b>test</b>")


def test_speaker_survives_prompt_edits(monkeypatch):
    cfg = configure(monkeypatch, "chatroom_123456789abc")
    old = group.digest(group.route_key(cfg, CHAT), 42)
    cfg["speaker_scope"] = cfg["settings_revision"]
    cfg["settings_revision"] = "new"
    assert group.speaker_key(cfg, CHAT, 42) == old
    assert group.speaker_key(cfg, CHAT, 43) != old
    assert group.speaker_key(cfg, CHAT - 1, 42) != old
    assert group.digest(group.route_key(cfg, CHAT), 42) != old


def test_site_source_label(monkeypatch):
    cfg = configure(monkeypatch, "chatroom_123456789abc")
    assert mirror.telegram_text("ET", "你好")["text"].startswith("Portal · ET")
    for title in ("TFI-dirtybase", "测试😀站点"):
        cfg["source_label"] = title
        params = mirror.telegram_text("ET", "你好")
        assert params["text"] == f"{title} · ET\n\n你好"
        italic, bold = json.loads(params["entities"])
        raw = params["text"].encode("utf-16-le")
        assert raw[:italic["length"] * 2].decode("utf-16-le") == title + " · "
        assert raw[bold["offset"] * 2:][:bold["length"] * 2].decode("utf-16-le") == "ET"


def test_final_answer_with_provider_artifact():
    part = dict(type="text", text=json.dumps(dict(kind="answer", answer="安全回答", review=None)))
    parts = [part, dict(type="artifact_reference", name="provider_response.json")]
    def call(method, **kwargs):
        if method == "GetInputState":
            return dict(input_state=dict(state="completed", work=dict(state="completed"), reply_message_ids=["r"]))
        return dict(messages=[dict(message_id="r", role="agent", author_id="duty", reply_to_message_id="q",
                                   content_parts=parts)])
    assert group_support.observe(call, "duty", "q") == ("安全回答", None)
    parts.append(part)
    assert group_support.observe(call, "duty", "q") == (group_support.RETRY, None)
    parts[-1] = {"type": "tool_call"}
    assert group_support.observe(call, "duty", "q") == (group_support.RETRY, None)


def test_site_sync_and_two_local_duties(lineage, telepus_schema, monkeypatch, tmp_path):
    from tests.support.instance_test_support import select_instance
    from management_portal.features.telepus import configuration, group_setup
    from management_portal import permission_system
    import pytest
    instance = select_instance(monkeypatch, tmp_path / 'site')
    first, second = [backend.create_chatroom(ALICE, [BOB])["chatroom_id"] for _ in range(2)]
    monkeypatch.setattr(permission_system, 'allows_roles', lambda *a: True)
    monkeypatch.setattr(permission_system, 'allows_elements', lambda *a: True)
    monkeypatch.setattr(group_setup, 'check_group', lambda *a: {'title': '公开群'})
    def call(actor, instruction, args, **kw):
        if instruction == 'GetChatroom':
            return {'chatroom': backend.get_chatroom(actor, args['chatroom_id'])}
        if instruction == 'GetResident':
            return {'resident': {'title': '本站答疑'}}
        if instruction == 'GetResidentTextInputSnapshot':
            return dict(backend='provider_api', settings_revision='v1',
                        settings=dict(prompt_injection=dict(preset='pure'), allow_subagents=False,
                                      allow_request_permission=False, prompt_context=dict(history=dict(enabled=False))))
        raise AssertionError(instruction)
    monkeypatch.setattr(group_setup.isa_client, 'call', call)
    state = dict(groups=dict(bot_id=81, username='demo_bot'))
    def bind(chat, room, **fields):
        group_setup.configure(instance, state, dict(action='bind', chat=chat, room=room, title='公开群',
                              public=True, bridge=BRIDGE, **fields), ALICE)
    bind(CHAT, first)
    before = mirror.route(CHAT, first, group.policy(CHAT))
    bind(CHAT, first)
    assert before == mirror.route(CHAT, first, group.policy(CHAT))
    assert BRIDGE in next(r for r in backend.resource_records() if r['resource_id'] == first)['members']
    assert BRIDGE not in backend.get_chatroom(ALICE, first)['members']
    with pytest.raises(configuration.SetupError):
        bind(-55, first)
    adapter = TelegramAdapter(RouterCore(schema=telepus_schema))
    def send(chat, mid, content):
        msg = {'chat': {'id': chat, 'type': 'supergroup'}, 'message_id': mid, 'text': content,
               'from': {'is_bot': False, 'id': 4455}}
        return adapter.handle_update({'message': msg, 'update_id': mid})['status']
    assert send(CHAT, 3, '/ask@demo_bot hello') == 'ignored'
    for i, (chat, room) in enumerate([(CHAT, first), (-55, second)]):
        target = 'resident_' + str(i + 3) * 12
        bind(chat, room, resident=target, guide='本群资料' + str(i))
        assert group.policy(chat)['resident'] == target
        assert send(chat, 10+i, 'normal') == 'ignored'
        assert send(chat, 20+i, '/ask@demo_bot hello') == 'support_queued'
    with adapter.router.store.connect() as c:
        rows = c.execute(f"SELECT kind,subject FROM {out.table()} WHERE kind IN (?,?)", (out.ROOM,group.KIND)).fetchall()
        assert sum(row['kind'] == out.ROOM for row in rows) == 5
        assert len({row['subject'] for row in rows if row['kind'] == group.KIND}) == 2
    group_setup.configure(instance, state, dict(action='unbind', chat=CHAT), ALICE)
    assert not group.policy(CHAT) and mirror.binding(-55, group.policy(-55)) == second
    assert not group_setup.bridge_member(first)
    assert group_setup.bridge_member(second) == [BRIDGE]


def test_post_uses_one_snapshot_for_all_groups_and_parts(monkeypatch):
    room = "chatroom_1234567890ab"
    cfg = configure(monkeypatch, room)
    cfg["group_ids"] = [-n for n in range(1, 201)] + [CHAT]
    read = Mock(return_value=cfg)
    for module in (group_support, mirror):
        monkeypatch.setattr(module, "setting", read)
    enqueue = Mock()
    monkeypatch.setattr(out.tasks, "enqueue", enqueue)
    mirror.on_post(None, room, "alice", "post", "x" * 4000)
    read.assert_called_once_with("telegram_group_support")
    assert enqueue.call_count == 3
    assert {c.kwargs["payload"]["chat"] for c in enqueue.call_args_list} == {CHAT}
    assert len({c.kwargs["payload"]["route"] for c in enqueue.call_args_list}) == 1
    cfg["chatrooms"]["-1"] = room
    mirror.on_post(None, room, "alice", "duplicate", "blocked")
    assert enqueue.call_count == 3
