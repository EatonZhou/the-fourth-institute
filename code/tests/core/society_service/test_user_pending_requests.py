"""A User's waiting questions across Conversations, checked against their holders' current state.

:module: resident.conversation
"""
from __future__ import annotations

import pytest

from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_common.async_questions import question_answer_id, question_message_parts
from management_common.principal.principal_core import mailbox_origin, message_origin
from management_portal import permission_system
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import access as resident_access, conversation_records as resident_conversation_records, conversation_stream as resident_conversation_stream, input_queue_domain as resident_input_queue_domain, protocol as resident_protocol; from management_portal.society_service import user_pending_questions
from management_portal.society_service.resident.questions import prepare_question_answer
from tests.support.family_facade_test_support import facade, MEMBER, _register_test_member  # noqa: F401
from tests.support.resident_execution_test_support import input_delivery, resident_record  # noqa: F401
from tests.support.family_question_projection_test_support import question_round  # noqa: F401


CARD = '检查继续。\n```portal-question\n{"title":"选择测试范围？","options":["定向","全部"]}\n```'


def test_question_batch_keeps_holder_identity_and_answer_slots(resident_record, allowed, monkeypatch):
    from management_common.postgres.database import PostgresConnection
    _register_test_member(resident_record, 'synthetic worker')
    repo = resident_conversation_stream.get_repository()
    holders = [resident_record['resident_id'], MEMBER]
    sources = []
    for holder in holders:
        request = resident_input_queue_domain.build_message('user', 'synthetic', 'CASE-A')
        repo.append_message(holder, request)
        asked = resident_input_queue_domain.build_message('agent', CARD, holder, message_id='msg_' + 'e' * 32)
        asked['reply_to_message_id'] = request['message_id']
        sources.append(repo.append_message(holder, asked))
    from threading import get_ident
    reader = get_ident()
    queries = []
    execute = PostgresConnection.execute
    def counted(self, statement, *args, **kwargs):
        if get_ident() == reader:
            queries.append(statement)
        return execute(self, statement, *args, **kwargs)
    monkeypatch.setattr(PostgresConnection, 'execute', counted)
    keys = [(holder, source['message_id']) for holder, source in zip(holders, sources)]
    assert repo.question_set_states(keys) == dict.fromkeys(keys, 'open')
    assert len(queries) < 20
    _answer(repo, holders[0], sources[0])
    assert repo.question_set_states(keys) == {keys[0]: 'answered', keys[1]: 'open'}


def test_batch_question_states_preserve_answer_close_and_missing(resident_record, allowed):
    repo = resident_conversation_stream.get_repository()
    resident = resident_record['resident_id']
    sources = [_ask(repo, resident, 'CASE-A') for _ in range(3)]
    _answer(repo, resident, sources[1])
    repo.close_question_set(resident, sources[2]['message_id'], actor='CASE-A')
    keys = [(resident, source['message_id']) for source in sources]
    missing = (resident, 'msg_missing')
    assert repo.question_set_states([*keys, missing, keys[0]]) == dict(zip(keys, ['open', 'answered', 'closed']))
    with pytest.raises(ValueError):
        repo.question_set_state(*missing)


def test_pending_batches_queries_and_rechecks_permissions_next_call(resident_record, allowed, monkeypatch):
    from management_common.postgres.database import PostgresConnection
    resident = resident_record['resident_id']
    repo = resident_conversation_stream.get_repository()
    sources = [_ask(repo, resident, 'CASE-A') for _ in range(50)]
    source_keys = {(resident, source['message_id']) for source in sources}
    projected = []
    read_many = repo.agent_data.trace_chat_messages_many

    def project(keys):
        projected.extend(source_keys.intersection(keys))
        return read_many(keys)

    monkeypatch.setattr(repo.agent_data, 'trace_chat_messages_many', project)
    queries = []
    checks = []
    execute = PostgresConnection.execute
    may_answer = user_pending_questions._may_answer
    def counted_sql(self, statement, *args, **kwargs):
        queries.append(statement)
        return execute(self, statement, *args, **kwargs)
    def counted_permission(*args):
        checks.append(args)
        return may_answer(*args)
    monkeypatch.setattr(PostgresConnection, 'execute', counted_sql)
    monkeypatch.setattr(user_pending_questions, '_may_answer', counted_permission)
    assert len(_pending('CASE-A')) == 50
    assert len(checks) == 1
    assert len(queries) < 100
    monkeypatch.setattr(permission_system, 'allows', lambda *args, **kwargs: False)
    assert _pending('CASE-A') == []
    assert len(checks) == 2
    monkeypatch.setattr(permission_system, 'allows', lambda *args, **kwargs: True)
    assert len(_pending('CASE-A')) == 50
    assert len(checks) == 3
    assert len(projected) == 50 and set(projected) == source_keys
    changed = sources[0]
    repo.update_message(resident, changed['message_id'], message={
        **changed, 'content_parts': [{'type': 'text', 'text': 'withdrawn'}],
    })
    projected.clear()
    assert len(_pending('CASE-A')) == 49
    assert projected == []


def test_pending_batches_identity_without_workspace_reads(resident_record, allowed, monkeypatch, record_property):
    from management_portal.society_service.resident import catalog as resident_catalog, record_domain as resident_record_domain

    _register_test_member(resident_record, 'synthetic worker')
    repo = resident_conversation_stream.get_repository()
    holders = [resident_record['resident_id'], MEMBER]
    sources = [_ask(repo, holder, 'CASE-A') for holder in holders]
    catalog = resident_catalog.get_catalog()
    original = catalog.get_identity_records
    batches = []

    def identities(requested):
        batches.append(list(requested))
        return original(batches[-1])

    def forbidden(*args, **kwargs):
        raise AssertionError('pending reads must not assemble full Workspace projections')

    monkeypatch.setattr(catalog, 'get_identity_records', identities)
    monkeypatch.setattr(resident_record_domain, 'find_resident', forbidden)
    listed = _pending('CASE-A')
    assert {item['source_message_id'] for item in listed} == {source['message_id'] for source in sources}
    assert len(batches) == 1
    assert sorted(batches[0]) == sorted(holders)
    record_property('before_full_resident_reads', len(holders))
    record_property('after_full_resident_reads', 0)
    record_property('after_identity_batches', len(batches))

    # A removed identity is omitted by the canonical batch, never resurrected
    # through a full-record fallback. The other holder remains answerable.
    monkeypatch.setattr(catalog, 'get_identity_records', lambda requested: original([holders[1]]))
    assert [item['source_resident_id'] for item in _pending('CASE-A')] == [holders[1]]


def test_pending_skips_finished_family_questions_before_relay_reads(marked_round, allowed, monkeypatch,
                                                                  record_property):
    facade, repo, outer, inner, native, service, save = marked_round
    save('userInputResponse', status='expired')
    sources = []
    for _ in range(3):
        asked = resident_input_queue_domain.build_message('agent', CARD, MEMBER)
        asked['reply_to_message_id'] = inner['message_id']
        sources.append(repo.append_message(MEMBER, asked))
    _answer(repo, MEMBER, sources[1])
    repo.close_question_set(MEMBER, sources[2]['message_id'], actor='CASE-A')
    original = family_facade.relayed_replies_many
    batches = []

    def relays(records, requested):
        batches.append(requested)
        # Identity-only reads must retain the facade's canonical Family role.
        assert family_facade.is_facade(records[facade['resident_id']])
        return original(records, requested)

    monkeypatch.setattr(family_facade, 'relayed_replies_many', relays)
    listed = _pending('CASE-A')
    assert [item['source_message_id'] for item in listed] == [sources[0]['message_id']]
    relayed_ids = batches[0][facade['resident_id']]
    assert sources[0]['message_id'] in relayed_ids
    assert sources[1]['message_id'] not in relayed_ids
    assert sources[2]['message_id'] not in relayed_ids
    for related in (facade['resident_id'], MEMBER):
        assert user_pending_questions.list_user_pending_requests(
            'CASE-A', related_resident_id=related)['requests'] == listed
    batches.clear()
    assert user_pending_questions.list_user_pending_requests(
        'CASE-A', related_resident_id='resident_000000000000')['requests'] == []
    assert not batches

    record_property('before_question_set_relay_candidates', len(sources))
    record_property('after_question_set_relay_candidates', 1)


@pytest.fixture
def allowed(monkeypatch):
    """Everyone may answer everywhere unless a test narrows it."""
    monkeypatch.setattr(resident_access, "can_manage_resident", lambda record, actor, **kw: True)
    monkeypatch.setattr(resident_access, "resident_deliverable_to_actor", lambda record, actor: True)
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, arguments=None: True)


def _pending(actor):
    return user_pending_questions.list_user_pending_requests(actor)["requests"]


def _ask(repo, resident_id, input_author, *, text=CARD, origin_initiator=""):
    request = resident_input_queue_domain.build_message("user", "请检查", input_author)
    if origin_initiator:
        request["origin"] = message_origin(input_author, initiated_by=origin_initiator)
    repo.append_message(resident_id, request)
    asked = resident_input_queue_domain.build_message("agent", text, resident_id)
    asked["reply_to_message_id"] = request["message_id"]
    return repo.append_message(resident_id, asked)


def _run_repair():
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service import background_handlers, background_tasks as tasks
    from management_portal.society_service.state_store import get_lineage_data_store

    with get_lineage_data_store().database.transaction() as c:
        queued = c.execute(f"SELECT task_id FROM {tasks.table()} WHERE kind=%s AND state='queued'",
                           (tasks.REPAIR,)).fetchall()
    assert queued
    for row in queued:
        with get_lineage_data_store().database.transaction() as c:
            job = tasks.store.claim_one(c, "test-worker", tasks.REPAIR, row["task_id"],
                                        owner_service="SocietyService", lease_seconds=90)
        with attempt_scope(job):
            background_handlers.repair(row["task_id"], job["payload"])


def _answer(repo, resident_id, source):
    answer = {"message_id": question_answer_id(resident_id, source["message_id"]), "role": "user", "content_parts": [
        {"type": "text", "text": "定向"},
        {"type": "async_question_answer", "source_message_id": source["message_id"],
         "answers": [{"question_index": 0, "answer": "定向"}]}]}
    content, message = prepare_question_answer(resident_id, answer, repo)
    repo.append_message(resident_id, resident_input_queue_domain.build_message(
        "user", content, "CASE-A", message_id=message["message_id"], content_parts=message["content_parts"]))


def test_question_set_waits_for_the_input_author_until_answered(resident_record, allowed):
    """问题集只列给发起这一轮的 User，回答后不再列出，阅读不算回答"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    source = _ask(repo, resident_id, "CASE-A")
    expected = {
        "key": f"{resident_id}/message/{source['message_id']}",
        "source_resident_id": resident_id, "source_message_id": source["message_id"],
        "resident_id": resident_id, "message_id": source["message_id"], "kind": "question_set",
    }
    listed = _pending("CASE-A")
    assert [{key: item[key] for key in expected} for item in listed] == [expected]
    assert set(listed[0]) == {*expected, "created_at", "title"}
    from management_portal.society_service.resident import record_domain as resident_record_domain
    assert listed[0]["title"] == resident_record_domain.find_resident(resident_id)["title"]
    assert "选择测试范围" not in repr(listed)
    assert _pending("someone-else") == []
    assert _pending("case-a") == listed  # User IDs compare without case.
    assert _pending("CASE-A") == listed  # Reading answers nothing.
    _answer(repo, resident_id, source)
    assert _pending("CASE-A") == []


def test_old_questions_are_not_cut_off_by_later_messages(resident_record, allowed):
    """较早的问题不会因后续大量消息被截断遗漏"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    source = _ask(repo, resident_id, "CASE-A")
    for index in range(resident_protocol.REQUEST_SCAN_MESSAGES + 5):
        repo.append_message(resident_id, resident_input_queue_domain.build_message("agent", f"进展 {index}"))
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [source["message_id"]]


def test_resident_inputs_question_marks_and_managers_ask_no_one(resident_record, allowed):
    """Resident 发起的轮次、只带问号的文字都不产生待答问题，也不发给可管理者"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    other = "resident_0afd9a0731f7"
    _ask(repo, resident_id, other, origin_initiator=other)
    _ask(repo, resident_id, "CASE-A", text="要不要继续？请告诉我？")
    assert _pending("CASE-A") == []
    assert _pending(other) == []


def test_repair_asks_the_user_who_merged_a_mailbox_input(resident_record, allowed, monkeypatch):
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    request = resident_input_queue_domain.build_message("user", "合并的输入")
    request.update(author_id="mailbox", origin=mailbox_origin("CASE-A"))
    repo.append_message(resident_id, request)
    asked = resident_input_queue_domain.build_message("agent", CARD, resident_id)
    asked["reply_to_message_id"] = request["message_id"]
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise RuntimeError("index unavailable during delivery")

        patch.setattr(user_pending_questions, "rows_for", unavailable)
        repo.append_message(resident_id, asked)
    _run_repair()
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [asked["message_id"]]
    assert _pending("someone-else") == []


@pytest.mark.parametrize("origin", [
    None,
    mailbox_origin("resident_0afd9a0731f7"),
    {**mailbox_origin("CASE-A"), "initiated_by": {"kind": "user", "id": "mailbox"}},
    {**mailbox_origin("CASE-A"), "sender": "mailbox"},
    message_origin("someone-else", initiated_by="CASE-A"),
])
def test_mailbox_input_without_a_valid_user_origin_is_skipped(monkeypatch, origin):
    from types import SimpleNamespace

    monkeypatch.setattr(user_pending_questions, "_answered_inputs", lambda *args: ["input"])
    repo = SimpleNamespace(message=lambda *args: {"role": "user", "author_id": "mailbox", "origin": origin})
    assert user_pending_questions.asked_users("resident_0afd9a0731f7", {}, repo) == {}


def test_closing_removes_the_question_and_announces_it(resident_record, allowed):
    """关闭问题集后不再列出，并产生 Mailbox 可见的消息更新事件"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    source = _ask(repo, resident_id, "CASE-A")
    cursor = repo.events_after(resident_id, 0)["cursor"]
    resident_protocol.respond_resident_user_input(resident_id, "CASE-A", {
        "message_id": source["message_id"], "action": "cancel"})
    assert _pending("CASE-A") == []
    events = repo.events_after(resident_id, cursor)["events"]
    assert any(event["event_type"] == resident_conversation_records.MESSAGE_UPDATED
               and event["payload"]["message"]["message_id"] ==source["message_id"] for event in events)


def test_a_user_who_may_not_answer_there_is_not_shown_the_question(resident_record, monkeypatch, allowed):
    """当前没有回答资格的 User 看不到该问题，恢复资格后重新出现"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    _ask(repo, resident_id, "CASE-A")
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, arguments=None: False)
    assert _pending("CASE-A") == []
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, arguments=None: True)
    assert len(_pending("CASE-A")) == 1


@pytest.fixture
def marked_round(question_round):
    """The same round with the relay mark every current relay gives the member's input."""
    facade, repo, outer, _, _, service, save = question_round
    facade_id = facade["resident_id"]
    request = resident_input_queue_domain.build_message("user", "Check this", "CASE-A")
    repo.append_message(facade_id, request)
    repo.set_input_state(facade_id, request["message_id"], "queued")
    inner = {**resident_input_queue_domain.build_message("user", "Check this", "CASE-A"),
             "business_ref": family_facade.relay_mark(facade_id, request["message_id"])}
    repo.append_message(MEMBER, inner)
    repo.set_input_state(MEMBER, inner["message_id"], "running")
    family_facade.complete_relay((facade_id, request["message_id"]), MEMBER, inner["message_id"])
    save("userInputResponse", status="expired")  # The base round's unmarked request is over.
    marked = "4" * 32

    def save_marked(kind="userInputRequest", **extra):
        return save(kind, request_id=marked, item_id="item-marked", **extra)

    native = resident_input_queue_domain.build_message("agent", "", MEMBER, content_parts=[save_marked()])
    native["reply_to_message_id"] = inner["message_id"]
    repo.append_message(MEMBER, native)
    return facade, repo, request, inner, native, service, save_marked


def test_family_member_question_opens_at_the_facade_once(marked_round, allowed):
    """Family 成员的原生问题与问题集各列一次，在门面打开，key 保持成员原消息"""
    facade, repo, outer, inner, native, service, save = marked_round
    facade_id = facade["resident_id"]
    assert family_facade.relay_sources_of(MEMBER, inner["message_id"]) == [(facade_id, outer["message_id"])]
    asked = resident_input_queue_domain.build_message("agent", "", MEMBER)
    asked["reply_to_message_id"] = inner["message_id"]
    asked["content_parts"] = question_message_parts(
        "", [{"question_index": 0, "title": "Which scope?", "options": ["Small", "All"]}], MEMBER, asked["message_id"])
    repo.append_message(MEMBER, asked)
    listed = {item["source_message_id"]: item for item in _pending("CASE-A")}
    assert set(listed) == {native["message_id"], asked["message_id"]}
    assert listed[native["message_id"]]["kind"] == "question"
    assert listed[asked["message_id"]]["kind"] == "question_set"
    for message_id, item in listed.items():
        assert (item["source_resident_id"], item["resident_id"], item["message_id"]) == (MEMBER, facade_id, message_id)
        assert item["key"] == f"{MEMBER}/message/{message_id}"
        assert family_facade.relayed_reply(facade, message_id)["worker_id"] == MEMBER

    cursor = repo.events_after(MEMBER, 0)["cursor"]
    result = resident_protocol.respond_resident_user_input(facade_id, "CASE-A", {
        "message_id": native["message_id"], "answers": {"scope": {"answers": ["定向"]}}})
    assert result["status"] == "answered"
    save("userInputResponse", status="answered", answers={"scope": {"answers": ["定向"]}})
    events = repo.events_after(MEMBER, cursor)["events"]
    assert any(event["event_type"] == resident_conversation_records.MESSAGE_UPDATED
               and event["payload"]["message"]["message_id"] ==native["message_id"] for event in events)
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [asked["message_id"]]


def test_native_settlement_uses_current_transaction_without_per_message_reads(marked_round, allowed, monkeypatch):
    """原生提问按事务中已提交的来源、回执和轮次核验，回滚时不清除原问题。"""
    _, repo, _, inner, native, _, save = marked_round
    database = repo.state_store.database
    save("userInputResponse", status="expired")

    def unexpected(*args, **kwargs):
        raise AssertionError("native settlement read Chat or Execution separately")

    monkeypatch.setattr(repo, "message", unexpected)
    monkeypatch.setattr(repo.agent_data, "interactive_tool_facts", unexpected)

    def settle(c):
        user_pending_questions.settle_native(c, MEMBER, input_id=inner["message_id"])
        assert not present(c)

    def present(c):
        return c.execute("SELECT 1 FROM conversation_question_recipients WHERE "
                         "source_resident_id=%s AND source_message_id=%s",
                         (MEMBER, native["message_id"])).fetchone()

    with pytest.raises(RuntimeError, match="roll back"):
        with database.transaction() as connection:
            assert present(connection)
            settle(connection)
            raise RuntimeError("roll back")
    with database.transaction() as connection:
        assert present(connection)
        settle(connection)


def test_native_request_expires_with_its_turn(marked_round, allowed):
    """原生请求所在轮次结束后即失效，不再列出"""
    facade, repo, outer, inner, native, service, save = marked_round
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [native["message_id"]]
    result = save("userInputResponse", status="expired")
    repo.append_message(MEMBER, resident_input_queue_domain.build_message("agent", "", MEMBER, content_parts=[result]))
    assert _pending("CASE-A") == []
    with repo.state_store.database.read() as c:
        assert not c.execute("SELECT 1 FROM conversation_question_recipients WHERE "
                             "source_resident_id=%s AND source_message_id=%s",
                             (MEMBER, native["message_id"])).fetchone()


def test_answer_native_request_with_persisted_execution(marked_round, allowed):
    """A live provider turn remains answerable when its Execution fact is in PostgreSQL."""
    facade, repo, _, _, message, service, _ = marked_round
    part = message["content_parts"][0]
    with get_agent_data_store().database.transaction() as connection:
        connection.execute(
            """INSERT INTO executions
               (execution_id, agent_id, actor_ref, provider, provider_turn_id, status, usage_json, created_at)
               VALUES (%s, %s, %s, 'codex', %s, 'running', '{}', now())""",
            (part["execution_id"], MEMBER, "CASE-A", part["turn_id"]),
        )

    assert any(item["source_message_id"] == message["message_id"] for item in _pending("CASE-A"))
    response = resident_protocol.respond_resident_user_input(facade["resident_id"], "CASE-A", {
        "message_id": message["message_id"], "action": "cancel",
    })
    assert response["status"] == "cancelled"
    assert service.append_input.call_args.kwargs["expected_turn_id"] == part["turn_id"]


def test_cancelled_relay_drops_its_native_request(marked_round, allowed):
    """门面原请求取消后，成员的原生请求不再列出"""
    facade, repo, outer, inner, native, service, save = marked_round
    assert len(_pending("CASE-A")) == 1
    repo.set_input_state(MEMBER, inner["message_id"], "cancelled")
    repo.set_input_state(facade["resident_id"], outer["message_id"], "cancelled")
    assert _pending("CASE-A") == []
    with repo.state_store.database.read() as c:
        assert not c.execute("SELECT 1 FROM conversation_question_recipients WHERE "
                             "resident_id=%s AND source_message_id=%s",
                             (facade["resident_id"], native["message_id"])).fetchone()


def test_reading_at_the_facade_needs_conversation_and_answer_rights(marked_round, monkeypatch, allowed):
    """门面处必须同时能读对话和回答，缺一不列"""
    _, _, _, _, native, _, _ = marked_round
    monkeypatch.setattr(permission_system, "allows",
                        lambda actor, instruction, arguments=None: instruction != "GetConversation")
    assert _pending("CASE-A") == []
    monkeypatch.setattr(permission_system, "allows",
                        lambda actor, instruction, arguments=None: instruction != "AnswerResidentRequest")
    assert _pending("CASE-A") == []
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, arguments=None: True)
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [native["message_id"]]


def test_an_unindexed_message_waits_for_housekeeping_without_read_repair(resident_record, monkeypatch, allowed):
    """刷新只报未就绪；维护补齐后才能读取完整列表。"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    original = user_pending_questions.rows_for
    monkeypatch.setattr(user_pending_questions, "rows_for", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    source = _ask(repo, resident_id, "CASE-A")
    with pytest.raises(user_pending_questions.PendingRepair) as refused:
        _pending("CASE-A")
    assert resident_id not in str(refused.value) and source["message_id"] not in str(refused.value)
    monkeypatch.setattr(user_pending_questions, "rows_for", original)
    with pytest.raises(user_pending_questions.PendingRepair):
        _pending('CASE-A')
    _run_repair()
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [source["message_id"]]
    assert [item["source_message_id"] for item in _pending("CASE-A")] == [source["message_id"]]


def test_refresh_filters_finished_rows_without_writes(resident_record, monkeypatch, allowed):
    from management_portal.society_service.state_store import get_lineage_data_store
    rid = resident_record['resident_id']
    repo = resident_conversation_stream.get_repository()
    source = _ask(repo, rid, 'CASE-A')
    _answer(repo, rid, source)
    store = get_lineage_data_store()
    def count():
        with store.database.read() as connection:
            return connection.execute('SELECT COUNT(*) AS n FROM conversation_question_recipients').fetchone()['n']
    before = count()
    assert before == 0
    def forbidden(*args, **kwargs):
        raise AssertionError('refresh must not repair or write')
    with monkeypatch.context() as read:
        read.setattr(store.database, 'write', forbidden)
        assert _pending('CASE-A') == []
        assert _pending('CASE-A') == []
    assert count() == before






def test_named_recipient_users_are_asked(resident_record, allowed):
    """消息明确列出的收件 User 也会收到"""
    resident_id = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    asked = resident_input_queue_domain.build_message("agent", CARD, resident_id)
    asked["recipients"] = [{"kind": "user", "id": "CASE-B"}]
    rows = user_pending_questions.rows_for(resident_id, asked, repo)
    assert [(row[0], row[3], row[5]) for row in rows] == [("case-b", resident_id, "question_set")]


@pytest.mark.parametrize("ready", [True, False])
def test_offline_question_migration_preserves_only_open_slots_and_repeats(resident_record, allowed, ready):
    """离线切换保留当前收件人，未完成过回填的库也保留全部待答卡。"""
    from scripts.maintenance import questions as upgrade
    from management_portal.society_service import user_pending_question_storage as storage

    rid = resident_record["resident_id"]
    repo = resident_conversation_stream.get_repository()
    db = repo.state_store.database
    with db.read() as c:
        assert not upgrade.exists(c, "lineage_meta")
        assert not upgrade.exists(c, "user_pending_requests")
        assert upgrade.exists(c, storage.TABLE)
    waiting, closed, answered = [_ask(repo, rid, "CASE-A") for _ in range(3)]
    repo.close_question_set(rid, closed["message_id"], actor="CASE-A")
    _answer(repo, rid, answered)
    with db.transaction() as c, c.raw.transaction(force_rollback=True):
        c.execute(f"DROP TABLE {storage.TABLE}")
        c.execute("CREATE TABLE lineage_meta(key text PRIMARY KEY,value text NOT NULL)")
        c.execute("CREATE TABLE user_pending_requests(user_id text,source_resident_id text,source_message_id text,resident_id text,created_at timestamptz DEFAULT now())")
        if ready:
            c.execute("INSERT INTO lineage_meta VALUES ('user_pending_requests','ready')")
        for source in ([waiting, closed, answered] if ready else [closed]):
            c.execute("INSERT INTO user_pending_requests(user_id,source_resident_id,source_message_id,resident_id) VALUES ('case-a',%s,%s,%s)",
                      (rid, source["message_id"], rid))
        assert upgrade.migrate_questions(c)["slots"] == 1
        assert upgrade.migrate_questions(c) == {"already_current": True}
        assert not upgrade.exists(c, "user_pending_requests")
        listed = c.execute(f"SELECT user_id,resident_id,source_message_id FROM {storage.TABLE}").fetchall()
        assert [(r["user_id"], r["resident_id"], r["source_message_id"]) for r in listed] == [
            ("case-a", rid, waiting["message_id"])]


def test_content_receipt_migration_preserves_replay_and_rejects_conflicts(resident_record):
    """已有空载荷终态回执阻止重复投递，正常业务事实仍严格校验。"""
    from scripts.maintenance import questions as upgrade
    from management_portal.society_service import publication_tasks as pub
    from management_portal.society_service.state_store import get_lineage_data_store

    with get_lineage_data_store().database.transaction() as c:
        kind = "society.followup"
        rid = resident_record["resident_id"]
        assert pub.stage(c, kind, "historical", {}, rid)
        pub.store.record(c, kind, "historical", terminal="succeeded",
                         merge={"result_ref": {"legacy_content_acknowledged": True, "notice_id": "keep"}})
        assert upgrade.publication_receipts(c) == 1
        assert upgrade.publication_receipts(c) == 0
        assert not pub.stage(c, kind, "historical", {"new": 1}, rid)
        assert pub.store.read_task(c, kind, "historical")["result_ref"] == {"notice_id": "keep"}
        assert pub.stage(c, kind, "current", {"operation": "x"}, rid)
        assert not pub.stage(c, kind, "current", {"operation": "x"}, rid)
        with pytest.raises(ValueError, match="different business facts"):
            pub.stage(c, kind, "current", {"operation": "y"}, rid)


def test_tool_selection_conversion_preserves_operation_scope():
    """同一工具的操作合并后仍保留原本的启用、必需和能力范围。"""
    from scripts.maintenance.questions import convert_selections

    rid = "tool_123456789abc"
    def lookup(key):
        assert key == "builtin:pulse"
        return {"resource_id": rid, "capabilities": ["GetPulse", "PublishPulseItem"]}

    raw = [{"ref": "application:pulse.read", "required": True},
           {"ref": "application:pulse.publish", "required": True}]
    expected = [{"ref": rid, "required": True, "capabilities": ["GetPulse", "PublishPulseItem"]}]
    assert convert_selections(raw, lookup) == expected
    assert convert_selections(expected, lookup) == expected
    with pytest.raises(ValueError, match="different enabled/required"):
        convert_selections([raw[0], {**raw[1], "required": False}], lookup)


def test_drop_metadata_verifies_the_installed_move_fences(resident_record):
    """咨询锁替代行锁后，两个绑定表的触发器都要匹配才允许删除旧表。"""
    from scripts.maintenance import questions as upgrade
    from management_portal.society_service import workspace_dependencies as fences
    from management_portal.society_service.state_store import get_lineage_data_store

    with get_lineage_data_store().database.transaction() as c, c.raw.transaction(force_rollback=True):
        c.execute("CREATE TABLE lineage_meta(key text PRIMARY KEY,value text NOT NULL)")
        c.execute("INSERT INTO lineage_meta VALUES ('schema','old')")
        with pytest.raises(ValueError, match="advisory fence"), c.raw.transaction():
            c.execute(f"DROP TRIGGER {fences._MOVE_FENCE} ON residents")
            upgrade.drop_metadata(c)
        c.execute("INSERT INTO lineage_meta VALUES ('unexpected','retain')")
        with pytest.raises(ValueError, match="metadata keys"):
            upgrade.drop_metadata(c)
        c.execute("DELETE FROM lineage_meta WHERE key='unexpected'")
        assert upgrade.drop_metadata(c) == 1
        assert upgrade.drop_metadata(c) == 0
        assert not upgrade.exists(c, "lineage_meta")


def test_tool_selection_migration_previews_and_preserves_other_settings(resident_record, monkeypatch):
    """预演与失败都回滚整批 Resident 设置，实际提交只替换旧工具引用。"""
    from psycopg.types.json import Jsonb
    from scripts.maintenance import questions as upgrade
    from management_portal.society_service.state_store import get_lineage_data_store
    rid = resident_record["resident_id"]
    key = "tool_123456789abc"
    old = "tool_987654321abc"
    record = {"resource_id": old, "tool_key": "portal:pulse.read", "mount": {"type": "portal", "name": "GetPulse"}}
    monkeypatch.setattr(upgrade, "list_tools", lambda: [record])
    monkeypatch.setattr(upgrade, "get_tool_by_key", lambda k: {"resource_id": key, "capabilities": ["GetPulse"]})
    with get_lineage_data_store().database.transaction() as c, c.raw.transaction(force_rollback=True):
        settings = {"custom": {"keep": True}, "capability_config": {
            "skills": [], "tools": [{"ref": old, "enabled": False}]}}
        c.execute("UPDATE residents SET execution_settings_json=%s WHERE resident_id=%s", (Jsonb(settings), rid))
        def read():
            return c.execute("SELECT execution_settings_json FROM residents WHERE resident_id=%s", (rid,)).fetchone()[0]
        assert upgrade.run("selections", check=True) == 1
        assert read() == settings
        assert upgrade.run("selections", check=False) == 1
        settings["capability_config"]["tools"] = [{"ref": key, "enabled": False, "capabilities": ["GetPulse"]}]
        assert read() == settings
        assert upgrade.run("selections", check=False) == 0


@pytest.mark.isolated_storage_shape
def test_stopped_service_migration_entry_reads_local_owner_facts(resident_record, allowed):
    """独立进程在停服窗口读取正式存储，预演完成后保留原模式。"""
    import json
    import subprocess
    import sys
    from management_common.runtime_configuration import configuration
    from scripts.maintenance import questions as upgrade

    repo = resident_conversation_stream.get_repository()
    rid = resident_record["resident_id"]
    asked = _ask(repo, rid, "CASE-A")
    db = repo.state_store.database
    with db.transaction() as c:
        c.execute("ALTER TABLE conversation_question_recipients RENAME TO saved_recipients")
        c.execute("CREATE TABLE lineage_meta(key text PRIMARY KEY,value text NOT NULL)")
        c.execute("INSERT INTO lineage_meta VALUES ('user_pending_requests','ready')")
        c.execute("CREATE TABLE user_pending_requests AS SELECT user_id,source_resident_id,source_message_id,"
                  "resident_id,created_at FROM saved_recipients WHERE source_message_id=%s", (asked["message_id"],))
    try:
        bootstrap = """
import os, runpy, sys
from dataclasses import replace
from management_common.runtime_configuration import bind_configuration, configuration
bind_configuration(replace(configuration(), database_url=os.environ['PORTAL_POSTGRES_TEST_DSN'],
                           database_namespace=sys.argv.pop(1), notifications_enabled=False, watch_filesystem=False))
runpy.run_module('scripts.maintenance.questions', run_name='__main__')
"""
        result = subprocess.run([sys.executable, "-c", bootstrap, configuration().database_namespace,
                                 "questions", "--check"], capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["slots"] == 1
        with db.read() as c:
            assert upgrade.exists(c, "user_pending_requests")
            assert not upgrade.exists(c, "conversation_question_recipients")
    finally:
        with db.transaction() as c:
            c.execute("DROP TABLE user_pending_requests, lineage_meta")
            c.execute("ALTER TABLE saved_recipients RENAME TO conversation_question_recipients")
