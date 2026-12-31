"""Quote replies: a user message quotes one message of the Conversation it goes to.

The sender names only the quoted message; the platform checks it and fills in
its author and the opening of its text, and the Resident reads them before
the message (decision_c524c775e0be ``quote``).  In a Family facade a quote of
a member's message goes straight back to that member, and the copy the
member receives points at its own message (decision_44cf587c1721).

:module: resident.conversation
"""

from __future__ import annotations
from management_portal.society_service import relay_domain
from tests.support.family_test_support import set_test_members
from tests.support.quote_replies_test_support import _register, _say, _stored, _text
from tests.support.family_test_support import set_role

import pytest

from management_portal.society_service.family import facade as family_facade, definition as family_definition; from management_portal.society_service.lineage import message_events as lineage_message_events; from management_portal.society_service import message_quotes, outward_messages; from management_portal.society_service.resident import access as resident_access, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, protocol as resident_protocol, record_domain as resident_record_domain
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from tests.support.isa_test_support import run
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401
from tests.support.resident_creation_test_support import future_creation_store

script_module = pytest.importorskip('management_portal.society_service.lineage.effect_script')










def test_provider_card_handles_do_not_enter_search_quotes_or_forwards(monkeypatch):
    """搜索、引用、转发只读取可见正文，保留原消息、代码和用户提供的示例。"""
    from management_portal.execution.message_projection import chat_text_matches
    from management_portal.society_service import message_forwarding

    widget = '\ue200genui\ue202{"display_automation":{"automation_id":"Automation_1234"}}\ue201'
    card = '\ue200genui\ue202{"display_report":{"report_id":"report_1234"}}\ue201'
    parts = [{"type": "text", "text": "Before\n" + widget[:10]},
             {"type": "text", "text": widget[10:] + "\n" + card + "\nAfter"}]
    source = {"role": "agent", "content_parts": parts}
    monkeypatch.setattr(resident_protocol, "get_resident_message", lambda *args: source)
    forwarded, = message_forwarding.read_sources("viewer", [{"resident_id": "resident_0123456789ab", "message_id": "a"}])
    assert forwarded["content"] == message_quotes.quote_text(source) == "Before\nAfter"
    assert chat_text_matches(parts, "after", role="agent")
    assert not chat_text_matches(parts, "automation_1234", role="agent")
    assert not chat_text_matches(parts, "report_1234", role="agent")
    assert "".join(part["text"] for part in parts) == "Before\n" + widget + "\n" + card + "\nAfter"
    preview = '\ue200visualize\ue202{"path":"/workspace/demo.html","mode":"wide"}\ue201'
    parts[:] = [{"type": "text", "text": "正文\n" + preview[:8]}, {"type": "text", "text": preview[8:]}]
    forwarded, = message_forwarding.read_sources("viewer", [{"resident_id": "resident_0123456789ab", "message_id": "a"}])
    assert forwarded["content"] == message_quotes.quote_text(source) == "正文"
    assert not chat_text_matches(parts, "demo.html", role="agent")
    assert not chat_text_matches(parts, "visualize", role="agent")
    multiline = preview.replace("{", "{\r\n  ").replace("}", "\r\n}") + "\n" + card.replace(":", ":\n  ")
    parts[:] = [{"type": "text", "text": "🌐前\n" + multiline[:15]},
                {"type": "text", "text": multiline[15:] + "\n后"}]
    forwarded, = message_forwarding.read_sources("viewer", [{"resident_id": "resident_0123456789ab", "message_id": "a"}])
    assert forwarded["content"] == message_quotes.quote_text(source) == "🌐前\n后"
    assert not any(chat_text_matches(parts, key, role="agent") for key in ("demo.html", "report_1234", "visualize"))
    for role, text in [("user", widget), ("agent", "~~~json\n" + widget + "\n~~~"),
                       ("agent", "`" + card + "`"), ("agent", widget[7:-1]),
                       ("agent", '\ue200genui\ue202{"display_report":{"title":"example"}}\ue201')]:
        assert message_quotes.quote_text({"role": role, "content_parts": [{"type": "text", "text": text}]}) == text


def test_named_packets_stay_in_the_reply_but_out_of_search_quotes_and_forwards(monkeypatch):
    """聊天只展示随附正文，命名输出仍能按原文路由。"""
    from management_portal.execution.message_projection import chat_text_matches
    from management_portal.society_service import message_forwarding
    from management_portal.society_service.lineage.primitives import parse_reply_packets

    art = '<packet>{"key":"art_brief","message":{"text":"workspace_ff5b173c6fb4/file/game-dev"}}</packet>'
    code = '<packet>{"key":"code_brief","message":{"text":"private instructions"}}</packet>'
    parts = [{"type": "text", "text": "已安排工作。\n" + art[:4]},
             {"type": "text", "text": art[4:] + "\n" + code}]
    source = {"role": "agent", "content_parts": parts}
    monkeypatch.setattr(resident_protocol, "get_resident_message", lambda *args: source)
    forwarded, = message_forwarding.read_sources("viewer", [{"resident_id": "resident_0123456789ab", "message_id": "a"}])
    assert forwarded["content"] == message_quotes.quote_text(source) == "已安排工作。"
    assert chat_text_matches(parts, "安排", role="agent")
    for needle in ("packet", "art_brief", "game-dev", "code_brief", "private instructions"):
        assert not chat_text_matches(parts, needle, role="agent")
        assert chat_text_matches(parts, needle, role="user")
    original = "".join(part["text"] for part in parts)
    assert original == "已安排工作。\n" + art + "\n" + code
    assert [p.key for p in parse_reply_packets(original)] == ["art_brief", "code_brief"]


def test_a_user_message_quotes_a_message_of_its_conversation_and_the_platform_fills_it_in(delivery_resident):
    """用户消息引用同一对话中的一条消息，平台填写作者和摘录

    DeliverMessage 的 message.quote 只给被引用消息的 message_id；平台填写作者和正文开头（最多 1000 字），之后不再改变：同一 message_id 重试沿用原引用，改引另一条消息按冲突拒绝。

    :importance: P1
    :design: decision_c524c775e0be
    """
    resident = delivery_resident["resident_id"]
    long_text = "第一行\n" + "长" * 1500
    _say(resident, "msg_00000000000000a1", long_text)

    sent = run("DeliverMessage", {"resident_id": resident, "message": {
        **_text("就这一段"), "quote": {"message_id": "msg_00000000000000a1"}}}, actor="sample_admin", key="quote").raise_for_error()

    quote = {"message_id": "msg_00000000000000a1", "author_id": resident, "text": long_text[:1000]}
    assert _stored(resident, sent["message_id"])["quote"] == quote
    shown = run("GetMessage", {"resident_id": resident, "message_id": sent["message_id"]}, actor="sample_admin")
    assert shown.raise_for_error()["message"]["quote"] == quote
    # A retry is the same message with the same quote; the same ID quoting another message conflicts.
    again = run("DeliverMessage", {"resident_id": resident, "message": {
        **_text("就这一段"), "quote": {"message_id": "msg_00000000000000a1"}}}, actor="sample_admin", key="quote").raise_for_error()
    assert again["message_id"] == sent["message_id"]
    _say(resident, "msg_00000000000000a2", "另一条回复")
    changed = run("DeliverMessage", {"resident_id": resident, "message": {
        "message_id": sent["message_id"], **_text("就这一段"), "quote": {"message_id": "msg_00000000000000a2"}}},
        actor="sample_admin")
    assert changed.error["code"] == "instruction.conflict"
    assert _stored(resident, sent["message_id"])["quote"] == quote


@pytest.mark.parametrize("kind, expected", [("image", "[图片] diagram.png"), ("file", "[文件] diagram.png")])
def test_a_quote_of_an_attachment_uses_the_shared_excerpt_contract(delivery_resident, kind, expected):
    """引用附件沿用相同权限与消息 ID 合同，摘要不复制上传或暴露存储地址。

    :importance: P1
    :design: decision_c524c775e0be
    """
    resident = delivery_resident["resident_id"]
    source = "msg_00000000000000a3"
    _say(resident, source, "", content_parts=[{"type": kind, "name": "diagram.png", "path": "/private/diagram.png"}])
    sent = run("DeliverMessage", {"resident_id": resident, "message": {
        **_text("看这里"), "quote": {"message_id": source}}}, actor="sample_admin").raise_for_error()
    assert _stored(resident, sent["message_id"])["quote"] == {
        "message_id": source, "author_id": resident, "text": expected}
    parts = [{"type": "text", "text": "😀" * 1001}, {"type": kind, "name": "diagram.png"}]
    excerpt = message_quotes.quote_text({"content_parts": parts})
    assert len(excerpt) == 1000 and excerpt.endswith("\n" + expected)
    assert message_quotes.quote_text({"content_parts": [{"type": kind}]}) == expected.split(" ")[0]


def test_a_quote_names_one_message_with_text_that_the_sender_can_read_in_the_same_conversation(delivery_resident,
                                                                                              monkeypatch):
    """引用只能指向同一对话中发送者能读、有正文的一条消息

    缺少或多给字段、引用另一段对话或没有正文的消息、引用自己时按参数错误拒绝；发送者读不了时按无权限拒绝；info 消息和发给用户的消息不带引用。

    :importance: P1
    :design: decision_c524c775e0be
    """
    resident = delivery_resident["resident_id"]
    other = _register("另一个 Resident")["resident_id"]
    _say(resident, "msg_00000000000000b1", "可以引用的回复")
    _say(other, "msg_00000000000000b2", "别的对话里的回复")
    resident_conversation_stream.get_repository().append_message(resident, {
        "message_id": "msg_00000000000000b3", "role": "agent", "author_id": resident,
        "created_at": "2026-10-06T01:00:00Z", "content_parts": [{"type": "artifact_reference", "artifact_id": "a1"}],
    }, activated_at="2026-10-06T01:00:00Z")

    def send(quote, **arguments):
        return run("DeliverMessage", {"resident_id": resident, "message": {**_text("这条"), "quote": quote},
                                      **arguments}, actor="sample_admin")

    for quote in ({"message_id": "msg_00000000000000ff"}, {"message_id": "msg_00000000000000b2"},
                  {"message_id": "msg_00000000000000b3"}, {"message_id": ""},
                  {"message_id": "msg_00000000000000b1", "text": "自己写的摘录"}, "msg_00000000000000b1"):
        assert send(quote).error["code"] == "instruction.invalid_arguments", quote
    # An info carries only what it says, and a message to a user is the sender's own.
    assert send({"message_id": "msg_00000000000000b1"}, activation_policy="attach_to_next").error["code"] == \
        "instruction.invalid_arguments"
    to_user = run("DeliverMessage", {"user_id": "sample_admin", "message": {
        **_text("这条"), "quote": {"message_id": "msg_00000000000000b1"}}}, actor=resident)
    assert to_user.error["code"] == "instruction.invalid_arguments"
    assert [item["message_id"] for item in resident_conversation_stream.get_repository().read_messages(resident)] == [
        "msg_00000000000000b1", "msg_00000000000000b3"]
    # Only someone who can read the Conversation quotes from it.
    monkeypatch.setattr(resident_access, "resident_visible_to_actor", lambda record, actor: actor != "stranger")
    with pytest.raises(PermissionError):
        message_quotes.accept(_find_resident(resident), {"message_id": "msg_00000000000000b1"},
                              reader="stranger", message_id="msg_00000000000000b9")


def test_the_resident_reads_the_quoted_author_and_excerpt_before_the_message(delivery_resident):
    """收到带引用的消息时，提示先写引用的作者和摘录

    Resident 收到的输入在正文前有 <quoted-message> 块，写明被引用消息的作者（Resident 附标题）、message_id 和摘录。

    :design: decision_c524c775e0be
    """
    target = _register("引用测试")["resident_id"]
    _say(target, "msg_00000000000000c1", "第三节需要重写。")

    sent = run("DeliverMessage", {"resident_id": target, "message": {
        **_text("哪一段？"), "quote": {"message_id": "msg_00000000000000c1"}}}, actor="sample_admin").raise_for_error()

    job = resident_execution_work.read(_find_resident(target))
    assert job["user_message_id"] == sent["message_id"]
    from management_portal.society_service.resident.execution_domain import _prepare_resident_prompt
    job = _prepare_resident_prompt(_find_resident(target), job)
    assert (
        f'<quoted-message author="{target}" author_title="引用测试" message_id="msg_00000000000000c1">\n'
        "第三节需要重写。\n</quoted-message>\n\n哪一段？"
    ) in job["actual_sent_prompt"]
    # The Conversation shows the message as written; the quote is a field of its own.
    assert _stored(target, sent["message_id"])["content_parts"] == [{"type": "text", "text": "哪一段？"}]


@pytest.fixture
def family(delivery_resident, monkeypatch):
    """A facade with one member; sample_admin's first request was relayed to the member, who answered it."""

    member = delivery_resident["resident_id"]
    facade = _register("Family 门面")["resident_id"]
    set_role(facade, family_id="fbi_quote00001", actor="sample_admin")
    set_test_members(facade, [member])
    members = {member}
    monkeypatch.setattr(family_facade, "family_member_ids", lambda record: set(members))
    monkeypatch.setattr(family_facade, "family_members", lambda record: [
        found for rid in sorted(members) if (found := _find_resident(rid)) is not None
    ])
    marks = {}
    monkeypatch.setattr(family_facade, "validate_relay", lambda business_ref, actor: marks.get(business_ref))
    monkeypatch.setattr(family_facade, "relay_delegates", lambda source, member_id: source is not None)

    def ask(text, quote="", key=""):
        message = {**_text(text), **({"quote": {"message_id": quote}} if quote else {})}
        return run("DeliverMessage", {"resident_id": facade, "message": message}, actor="sample_admin",
                   key=key).raise_for_error()["message_id"]

    def relay(request_id, copy_id):
        mark = family_facade.relay_mark(facade, request_id)
        marks[mark] = (facade, request_id)
        stored = _stored(facade, request_id)
        resident_protocol.deliver_resident_input({"resident_id": member, "message": {
            "message_id": copy_id, "role": "user", "content_parts": stored["content_parts"]}},
            # The Router delivers as the sender, so the member sees the sender as the author.
            "sample_admin", delivery_context=resident_protocol.ResidentDeliveryContext(business_ref=mark))
        return _stored(member, copy_id)

    first = ask("登录页 500 了")
    relay(first, "msg_00000000000001c1")
    _say(member, "msg_00000000000001d1", "已修好，原因是会话过期。", reply_to_message_id="msg_00000000000001c1")
    return {"member": member, "facade": facade, "members": members, "ask": ask, "relay": relay, "first": first}


def test_a_facade_request_quotes_a_member_reply_shown_there_as_the_familys(family):
    """门面对话中可以引用显示在那里的成员回复，作者记为门面

    门面对话里显示的成员回复可以被引用；引用的作者与显示一致，是门面。

    :module: lineage.team
    :design: decision_44cf587c1721, decision_c524c775e0be
    """
    facade = family["facade"]

    asked = family["ask"]("这次又出现了", quote="msg_00000000000001d1")

    assert _stored(facade, asked)["quote"] == {
        "message_id": "msg_00000000000001d1", "author_id": facade, "text": "已修好，原因是会话过期。"}


def test_a_quote_of_a_members_message_goes_straight_back_to_that_member(family, monkeypatch):
    """引用成员的回复或成员发出的消息时，请求直接交回该成员

    门面收到的消息引用成员的回复或成员以门面发出的消息时，到达事件带 direct_member_id；引用门面中的请求（包括发送者自己的）、成员已离开 Family、在回收站或读不了附件时不带，按常规路由。

    :module: lineage.team
    :importance: P1
    :design: decision_44cf587c1721
    """
    from management_portal.society_service.resident import execution_provider as resident_execution_provider, workspace_domain as resident_workspace_domain

    facade, member, ask = family["facade"], family["member"], family["ask"]
    record = _find_resident(facade)
    _say(facade, "msg_00000000000001e1", "需要你决定发布时间。", recipients=[{"kind": "user", "id": "sample_admin"}],
         origin=outward_messages.message_origin(facade, initiated_by=member))
    _say(facade, "msg_00000000000001e2", "别人的请求", role="user", author_id="CASE-A")

    def routed(quote):
        return family_facade.quoted_member(record, _stored(facade, ask("接着说", quote=quote)))

    # A member's reply and a message a member sent out go back to the member.
    assert routed("msg_00000000000001d1") == member
    assert routed("msg_00000000000001e1") == member
    # A quoted request, the sender's own included, is routed as usual.
    assert routed(family["first"]) == ""
    assert routed("msg_00000000000001e2") == ""
    assert family_facade.quoted_member(record, _stored(facade, ask("没有引用"))) == ""
    # The Router's arrival Event carries the member.
    asked = ask("第三次", quote="msg_00000000000001d1")
    repository = resident_conversation_stream.get_repository()
    arrival = lineage_message_events.arrival_details(repository, facade, asked, "sample_admin", record)
    assert arrival["direct_member_id"] == member
    event = lineage_message_events.arrival_event("source_1", facade, {**arrival, "occurred_at": "2026-10-06T02:00:00Z"})
    assert event.payload["direct_member_id"] == member

    # A deleted member, gone from the Family, or not reading the request's images is passed over.
    with monkeypatch.context() as patched:
        find = resident_record_domain.find_resident_for_admission
        patched.setattr(resident_record_domain, "find_resident_for_admission", lambda rid: None if rid == member else find(rid))
        assert routed("msg_00000000000001d1") == ""
    family["members"].clear()
    set_test_members(facade, [])
    # Re-evaluate the already accepted quote after membership changes. A new
    # quote of a departed member's hidden reply must be rejected at admission.
    assert family_facade.quoted_member(record, _stored(facade, asked)) == ''
    refused = run('DeliverMessage', {'resident_id': facade, 'message': {
        **_text('接着说'), 'quote': {'message_id': 'msg_00000000000001d1'}}}, actor='sample_admin')
    assert refused.status == 'failed' and '被引用的消息不在' in refused.error['message']
    family["members"].add(member)
    set_test_members(facade, [member])

    image = {"type": "image", "media_type": "image", "upload_id": "upl_x", "name": "shot.png"}
    message = {**_stored(facade, ask("看图", quote="msg_00000000000001d1")), "content_parts": [image]}

    class Provider:
        def __init__(self, reads_images, local_tools=True):
            self.capabilities = type("Capabilities", (), {"supports_media": reads_images, "local_tools": local_tools})()

    monkeypatch.setattr(resident_execution_provider, "provider_for", lambda item: Provider(True))
    assert family_facade.quoted_member(record, message) == member
    monkeypatch.setattr(resident_execution_provider, "provider_for", lambda item: Provider(False))
    assert family_facade.quoted_member(record, message) == member
    monkeypatch.setattr(resident_execution_provider, "provider_for", lambda item: Provider(False, False))
    assert family_facade.quoted_member(record, message) == ""


def test_until_it_is_handed_over_a_quote_shows_its_member_not_the_router_choosing(family, monkeypatch):
    """引用成员消息的门面请求在交到成员前显示“正在交给 X”，不显示 Router 正在选择

    多成员 Family 中，排队的门面请求引用了某个成员的回复时，请求状态为 delivering 并指向该成员，门面状态为 family_waiting；同时有需要 Router 选择的请求时，门面状态仍为 family_routing。

    CASE-A 10-12: a quote of a member's reply waiting to be handed over showed "Family Router 正在选择成员".

    :design: decision_44cf587c1721
    """

    facade, member, ask = family["facade"], family["member"], family["ask"]
    family["members"].add(_register("另一个成员")["resident_id"])
    monkeypatch.setattr(family_facade, "family_members", lambda record: sorted(family["members"]))
    # The member answered the first request, so no request waits at a member.
    resident_conversation_stream.get_repository().set_input_state(member, "msg_00000000000001c1", "completed")
    record = _find_resident(facade)
    quoted, plain = ask("又出现了", quote="msg_00000000000001d1"), ask("新问题")

    def shown(*message_ids):
        return family_facade.project_snapshot(record, {
            "messages": [_stored(facade, message_id) for message_id in message_ids],
            "input_states": [{"message_id": message_id, "state": "queued"} for message_id in message_ids],
        })

    snapshot = shown(quoted)
    assert snapshot["messages"][0]["relay"]["state"] == "delivering"
    assert snapshot["messages"][0]["relay"]["resident_id"] == member
    assert snapshot["state"]["work_phase"] == family_facade.WAITING_PHASE
    assert snapshot["state"]["active_message_id"] == quoted
    assert snapshot["state"]["family_member"]["resident_id"] == member
    # Beside a request the Router still has to choose for, the facade shows the Router choosing.
    snapshot = shown(quoted, plain)
    assert snapshot["messages"][1]["relay"] == {"state": family_facade.ROUTING_STATE}
    assert snapshot["state"]["work_phase"] == family_facade.ROUTING_PHASE


def test_the_copy_a_member_receives_quotes_its_own_message_or_keeps_the_excerpt(family):
    """成员收到的转交副本引用它自己对话中的消息，不在时只保留作者和摘录

    Router 转交时副本的 quote 指向成员对话中的被引用消息（回复、请求的转交副本）；成员对话中没有这条消息时只保留作者和摘录。

    :module: lineage.team
    :design: decision_44cf587c1721, decision_c524c775e0be
    """
    facade, member, ask, relay = family["facade"], family["member"], family["ask"], family["relay"]
    _say(facade, "msg_00000000000001f1", "需要你决定发布时间。", recipients=[{"kind": "user", "id": "sample_admin"}],
         origin=outward_messages.message_origin(facade, initiated_by=member))

    reply_copy = relay(ask("又出现了", quote="msg_00000000000001d1"), "msg_00000000000001c2")
    request_copy = relay(ask("第一个问题还在吗", quote=family["first"]), "msg_00000000000001c3")
    outward_copy = relay(ask("周五发布", quote="msg_00000000000001f1"), "msg_00000000000001c4")

    # Its own reply, by the member; its own copy of the request, by the sender.
    assert reply_copy["quote"] == {"message_id": "msg_00000000000001d1", "author_id": member,
                                   "text": "已修好，原因是会话过期。"}
    assert request_copy["quote"] == {"message_id": "msg_00000000000001c1", "author_id": "sample_admin",
                                     "text": "登录页 500 了"}
    # The facade's record is not in the member's Conversation: only the author and excerpt remain.
    assert outward_copy["quote"] == {"author_id": facade, "text": "需要你决定发布时间。"}


def _route(payload: dict, quote: dict | None = None):
    from tests.support.family_router_script_test_support import _ask
    return _ask(quoted=payload.get('direct_member_id', ''), quote=quote,
                parts=[{'type': 'text', 'text': '接着说'}])


def test_the_router_hands_a_quoted_members_message_back_without_its_model():
    """引用成员的请求直接经目标检查转交；其余请求保留引用交给 Router。"""
    from tests.support.family_router_script_test_support import _assert_router_request, FACADE, MESSAGE_ID, ROUTER
    quote = {'message_id': 'msg_' + '2' * 16, 'author_id': FACADE, 'text': '已修好'}
    outcome, calls = _route({'direct_member_id': 'resident_bbbbbbbbbbbb'}, quote)
    assert outcome.status == 'succeeded'
    assert [name for name, _ in calls] == ['GetRelayContext', 'CheckRelayTarget', 'RelayRequest']
    assert calls[-1][1]['member_id'] == 'resident_bbbbbbbbbbbb'
    assert calls[-1][1]['message_id'] == MESSAGE_ID
    assert outcome.outputs['target'] == 'resident_bbbbbbbbbbbb' and outcome.outputs['confidence'] == 100
    outcome, calls = _route({}, quote)
    assert outcome.status == 'succeeded'
    _assert_router_request(calls, parts=[{'type': 'text', 'text': '接着说'}], quote=quote)
    assert outcome.outputs['router'] == ROUTER


ASKS = '先确认一件事。\n```portal-question\n{"title":"先修哪个页面？","options":["登录页","设置页"]}\n```'


def _answer_on_facade(family, source_id, answer="登录页"):
    from management_common.async_questions import question_answer_id

    return run("DeliverMessage", {"resident_id": family["facade"], "message": {
        "message_id": question_answer_id(family["member"], source_id), "role": "user", "content_parts": [
            {"type": "text", "text": answer},
            {"type": "async_question_answer", "source_message_id": source_id,
             "answers": [{"question_index": 0, "answer": answer}]},
        ]}}, actor="sample_admin")


@pytest.mark.parametrize("running", [False, True])
def test_questions_a_member_asks_on_the_facade_are_answered_back_to_that_member(family, monkeypatch, running):
    """成员在 Family 门面上提出的问题集，回答引用原回复并以同一答复 ID 转交给该成员

    A member reply shown on the facade may ask a question set (decision_1e2eb869bc10): the
    set and its state are the member's, and the answer quotes the reply so it goes back to the
    member with the set's own answer ID.

    :module: platform.core
    """

    facade, member = family["facade"], family["member"]
    record = _find_resident(facade)
    repository = resident_conversation_stream.get_repository()
    repository.commit_user_message(member, repository.stored_message(member, "msg_00000000000001c1"))
    if running:
        resident_protocol.change_resident_state(member, "sample_admin", state_domain="intake", transition="open")
        target = _find_resident(member)
        job = resident_execution_work.read(target)
        if not job.get("execution_id"):
            head, *waiting = job["queue"]
            job = {**head, "execution_id": "execution-" + "1" * 24, "queue": waiting}
        job["submitted_at"] = "2026-10-14T00:00:00Z"
        resident_execution_work.write(target, job)
        assert resident_execution_work.is_active(resident_execution_work.read(target))
    else:
        run("CancelInput", {"resident_id": member, "message_id": "msg_00000000000001c1"}, actor="sample_admin").raise_for_error()
    _say(member, "msg_00000000000001d2", ASKS, reply_to_message_id="msg_00000000000001c1")
    shown = family_facade.projected_reply(record, "msg_00000000000001d2")
    asked = next(part for part in shown["content_parts"] if part["type"] == "async_questions")
    assert "state" not in asked

    answered = _answer_on_facade(family, "msg_00000000000001d2").raise_for_error()["message_id"]

    assert answered == asked["answer_message_id"]
    stored = _stored(facade, answered)
    assert stored["content_parts"][0]["text"] == "关于你提出的问题「先修哪个页面？」，我的回答是：\n登录页"
    assert stored["quote"]["message_id"] == "msg_00000000000001d2"
    assert family_facade.quoted_member(record, stored) == member
    # The Router relays it: the member takes the copy under the set's answer ID, quoting its own questions.
    from management_portal.society_service.family import role_intake as family_quota

    monkeypatch.setattr(family_facade, "validate_relay", lambda ref, actor: family_facade.parse_relay_mark(ref))
    monkeypatch.setattr(family_quota.execution_port, "service", lambda: type("S", (), {"accounts": lambda self: {}})())
    relayed = relay_domain.relay_message(facade, answered, member, "sample_admin")
    assert relayed == {"status": "relayed", "member_id": member, "message_id": answered}
    if running:
        current = resident_execution_work.read(target)
        staged, = resident_execution_work.send_now_inputs(current)
        assert staged["user_message_id"] == answered
        assert not current.get("queue")
    copy = _stored(member, answered)
    assert copy["quote"]["message_id"] == "msg_00000000000001d2"
    assert repository.question_set_state(member, "msg_00000000000001d2") == "answered"
    shown = family_facade.projected_reply(record, "msg_00000000000001d2")
    assert next(part for part in shown["content_parts"] if part["type"] == "async_questions")["state"] == "answered"
    # A retry is the same answer.
    assert _answer_on_facade(family, "msg_00000000000001d2").raise_for_error()["message_id"] == answered


def test_a_members_questions_stay_open_on_the_facade_when_its_own_conversation_goes_on(family):
    """成员自己的对话继续后，它在 Family 门面上提出的问题集仍可作答

    :module: platform.core"""
    facade, member = family["facade"], family["member"]
    # This reply comes from an admitted turn. Preserve its immutable relay
    # mark in the member's trace before releasing the execution slot.
    repo = resident_conversation_stream.get_repository()
    repo.commit_user_message(member, repo.stored_message(member, "msg_00000000000001c1"))
    run("CancelInput", {"resident_id": member, "message_id": "msg_00000000000001c1"}, actor="sample_admin").raise_for_error()
    _say(member, "msg_00000000000001d3", ASKS, reply_to_message_id="msg_00000000000001c1")
    _say(member, "msg_00000000000001c9", "先别管了", role="user", author_id="sample_admin")

    shown = family_facade.projected_reply(_find_resident(facade), "msg_00000000000001d3")
    asked = next(part for part in shown["content_parts"] if part["type"] == "async_questions")
    assert "state" not in asked
    assert _answer_on_facade(family, "msg_00000000000001d3").raise_for_error()["message_id"] == asked["answer_message_id"]


def test_chat_text_projection_matches_legacy_browser_and_excerpts():
    """同一批消息验证历史投影、旧客户端解码和服务端摘录。"""
    import json
    import subprocess
    from pathlib import Path

    from management_portal.execution.message_projection import readable_chat_parts
    from management_portal.society_service.resident.conversation_records import message_from_storage

    card = '\ue200genui\ue202{"display_report":{"report_id":"one"}}\ue201'
    automation = '\ue200genui\ue202{"display_automation":{"automation_id":"two"}}\ue201'
    preview = '\ue200visualize\ue202{"path":"/workspace/示意.html","mode":"wide"}\ue201'
    example = '\ue200genui\ue202{"display_report":{"title":"test"}}\ue201'
    pretty = preview.replace("{", "{\r\n  ").replace("}", "\r\n}")
    formatted = automation.replace(":", ":\n  ")
    glyph = preview.replace("示意", "\uf8ff示意")
    multiple = card.replace('"report_id"', '"project_id":"two","report_id"')
    titled = card.replace('"report_id"', '"title":"保留","report_id"')
    cases = [
        ("agent", [card], "此处无法显示这张卡片。"),
        ("agent", [automation], "此处无法显示自动化卡片。"),
        ("agent", ["前\r\n" + card[:4], card[4:] + "\r\n后"], "前\r\n后"),
        ("agent", ["正文" + card + automation], "正文"),
        ("agent", ["🌐" + card + "末尾"], "🌐末尾"),
        ("agent", [preview], "预览"),
        ("agent", ["🌐正文\n" + preview[:7], preview[7:] + "\n" + card + "\n末尾"], "🌐正文\n末尾"),
        ("agent", ["前" + preview + "后"], "前后"),
        ("agent", ["🌐前\n" + pretty[:16], pretty[16:] + "\n" + formatted + "\n后"], "🌐前\n后"),
        ("agent", ["前" + pretty + "后" + card], "前后"),
        ("agent", [formatted], "此处无法显示自动化卡片。"),
        ("agent", [multiple], "此处无法显示这张卡片。"),
        ("agent", ["正文\n" + multiple + "\n" + titled], "正文\n" + titled),
        ("agent", [glyph], "预览"),
        ("agent", [preview[:-1] + "\n后文"], "后文"),
        ("agent", [pretty[:-1] + '\n"后文"'], '"后文"'),
        ("agent", [pretty[:pretty.index("示意")] + "\n后文"], "后文"),
        ("agent", [preview[:-3] + pretty], "预览"),
        ("agent", ["~~~\n" + pretty + "\n~~~\n" + pretty], "~~~\n" + pretty + "\n~~~"),
        ("user", [pretty], pretty),
        ("agent", [example.replace(":", ":\n")], example.replace(":", ":\n")),
        ("user", [preview], preview),
        ("agent", ["~~~json\n" + preview + "\n~~~"], "~~~json\n" + preview + "\n~~~"),
        ("agent", ["`" + preview + "`"], "`" + preview + "`"),
        ("agent", [preview[11:-1]], preview[11:-1]),
        ("agent", ["\n" + card + "\n\n尾行\n" + automation], "\n\n尾行"),
        ("agent", [card[:-1]], card[:-1]),
        ("agent", [example], example),
        ("user", [card], card),
    ]
    packet = '<packet>{"key":"art_brief","message":{"text":"a </packet> \\"{}\\" b"}}</packet>'
    other = '<PACKET>\n{\n  "message": {"data":{"n":1}}, "key":"code_brief"\n}\n</PACKET>'
    cases.extend([
        ("agent", [packet, "\n", other], "内部协作消息"),
        ("agent", [packet.removesuffix("</packet>")], "内部协作消息"),
        ("agent", ["🌐前\n" + packet[:3], packet[3:] + other + "\n后"], "🌐前\n后"),
        ("agent", ["正文" + packet + preview], "正文"),
        ("agent", ["前\n" + other + "\n" + card + "\n后"], "前\n后"),
        ("user", [packet], packet),
    ])
    for literal in ("~~~xml\n" + other + "\n~~~", "`" + packet + "`", packet[8:-9],
                    "<packet>example</packet>", '<packet>{"key":"unrelated"}</packet>',
                    '<packet>{"key":"sample","message":{"text":false}}</packet>',
                    packet[:24] + "\n后文", packet.replace("art_brief", "")):
        cases.append(("agent", [literal], literal))
    for constant in ("NaN", "Infinity", "-Infinity", '"NaN"', "null", "1"):
        envelope = automation.replace('"two"', '"two","extra":' + constant)
        expected = envelope if constant in {"NaN", "Infinity", "-Infinity"} else "此处无法显示自动化卡片。"
        cases.append(("agent", [envelope], expected))
    for blank in ("\ufeff", "\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\u00a0", "\u3000"):
        cases.extend([
            ("agent", [blank + card], "此处无法显示这张卡片。"),
            ("agent", [blank + preview], "预览"),
            ("agent", ["~~~\ncode\n~~~" + blank + "\n" + card], "~~~\ncode\n~~~" + blank),
        ])
    for sep in ("\u2028", "\u2029", "\r"):
        for literal in (f"`a{sep}{card}`", f"~~~example{sep}x\n{card}\n~~~"):
            cases.append(("agent", [literal], literal))
    messages = []
    for role, chunks, expected in cases:
        parts = [{"type": "text", "text": chunk} for chunk in chunks]
        message = message_from_storage({"message_id": "msg_" + "a" * 32, "role": role,
                                        "content_parts": parts, "created_at": "2026-10-01T00:00:00Z"})
        assert message["content_parts"] == parts
        assert "".join(p["text"] for p in readable_chat_parts(parts, role)) == expected
        assert bool(message.get("chat_text_projection")) == (expected != "".join(chunks))
        if "chat_text_projection" in message:
            assert message["chat_text_projection_version"] == 2
        messages.append(message)

    script = """
        import chat from './management_portal/static/chat_workspace_message_content.mjs';
        import fs from 'node:fs';
        globalThis.window = { PortalI18n: { t: text => text } };
        const messages = JSON.parse(fs.readFileSync(0, 'utf8'));
        const read = message => chat.agentDisplayMessage(message).content_parts.map(p => p.text).join("");
        const projected = messages.map(read);
        const legacy = messages.map(({chat_text_projection, chat_text_projection_version, ...raw}) => read(raw));
        const literal = {...messages[5], chat_text_projection: []};
        const old = {...literal, chat_text_projection_version: undefined};
        const compatibility = [read(literal), read(old), chat.agentDisplayText("正文" + literal.content_parts[0].text.slice(0, 7), true)];
        const translated = messages[0];
        const custom = read({...translated, chat_text_projection: [{start: 0, end: 1, keep: [[1, 6]]}]});
        window.PortalI18n.t = () => 'localized';
        console.log(JSON.stringify([projected, legacy, read(translated), custom, compatibility]));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=Path(__file__).resolve().parents[3],
                            input=json.dumps(messages), capture_output=True, text=True, check=True)
    expected = [value for _, _, value in cases]
    assert json.loads(result.stdout) == [expected, expected, "localized", "genui", [preview, "预览", "正文"]]
