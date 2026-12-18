"""Multi-Resident search reads Chat projections in bounded database batches.

:module: resident.conversation
:aspects: functional, performance
:design: decision_c524c775e0be
"""
from contextlib import contextmanager

import pytest

from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.resident import protocol as resident_protocol
from tests.support.database_test_support import guard_queries


def say(store, resident, mid, text, *, role="user", at="2026-10-09T00:00:00Z"):
    return store.display_chat_message(resident, {
        "message_id": mid, "role": role, "author_id": "CASE-A" if role == "user" else "portal",
        "created_at": at, "content_parts": [{"type": "text", "text": text}],
    })


def test_batch_chat_preserves_reset_fork_notice_payload_and_occurrence_order():
    """批量读取多个 Resident 的 Chat 与逐个读取一致，保留重置、fork、通知和请求顺序

    :design-point:"""
    store = AgentDataStore()
    a, b, fork, missing = [f"resident_{i:012x}" for i in range(4)]
    say(store, a, "archived", "old")
    store.record_context_reset(a, reset_at="2026-10-09T00:00:01Z", actor_ref="CASE-A", trace_position=store.trace_length(a))
    say(store, a, "body", "<user-message>literal</user-message>\n" + "数据库" * 10000)
    say(store, a, "notice", "failure", role="system", at="2026-10-08T00:00:00Z")
    say(store, b, "other", "Straße")
    store.fork_agent(source_agent_id=a, target_agent_id=fork, actor_ref="CASE-A", segment_ids=store.sequence_segment_ids(store.trace_sequence_id(a)))
    wanted = [a, b, fork, missing, a]
    expected = {rid: store.read_chat_messages(rid) for rid in wanted}
    assert store.read_chat_messages_many(wanted) == expected
    assert [m["message_id"] for m in expected[a]] == ["body", "notice"]
    assert expected[missing] == []
    assert store.read_chat_messages_many([]) == {}


def test_batch_chat_limit_keeps_the_newest_messages_of_each_resident():
    """批量读取带 limit 时，每个 Resident 与逐个读取一样只给最新的 limit 条

    :design-point:"""
    store = AgentDataStore()
    a, b = [f"resident_{i:012x}" for i in range(4, 6)]
    for index in range(5):
        say(store, a, f"a{index}", "text")
    say(store, b, "b0", "text")
    expected = {rid: store.read_chat_messages(rid, limit=2) for rid in (a, b)}
    assert store.read_chat_messages_many([a, b], limit=2) == expected
    assert [m["message_id"] for m in expected[a]] == ["a3", "a4"]


@pytest.mark.parametrize("size", [1, 53])
def test_search_batches_reads_with_exact_casefold_pagination_and_neighbors(monkeypatch, size):
    """跨 Resident 搜索按批读取，大小写折叠匹配、分页和前后相邻消息准确

    :design-point:"""
    store = AgentDataStore()
    repository = ResidentConversationRepository(None, store)
    ids = [f"resident_{i:012x}" for i in range(size)]
    for index, rid in enumerate(ids):
        say(store, rid, f"before_{index:03d}", "before")
        say(store, rid, f"hit_{index:03d}", "Straße 数据库")
        say(store, rid, f"after_{index:03d}", "after", role="system")
    monkeypatch.setattr(store, "read_chat_messages", lambda *_a, **_k: pytest.fail("per-Resident history read"))
    statements = []
    original_read = store.database.read
    @contextmanager
    def measured():
        with original_read() as connection:
            yield guard_queries(connection, statements=statements)
    monkeypatch.setattr(store.database, "read", measured)
    result = repository.search_messages(ids, "STRASSE", limit=1)
    hit = result["results"][0]
    assert hit["resident_id"] == ids[-1]
    assert hit["message"]["message_id"] == f"hit_{size - 1:03d}"
    assert hit["previous_message_id"] == f"before_{size - 1:03d}"
    assert hit["next_message_id"] == f"after_{size - 1:03d}"
    assert result["next_page_token"] == ("1" if size > 1 else "")
    # Trace/reset and payload/usage reads grow by batch, not by Resident.
    batches = (size + 49) // 50
    assert len(statements) <= 10 * batches
    rest = repository.search_messages(ids, "数据库", page_token="1", limit=200)
    assert [hit["message"]["message_id"] for hit in rest["results"]] == [
        f"hit_{i:03d}" for i in reversed(range(size - 1))
    ]
    assert rest["next_page_token"] == ""


def test_search_authorizes_one_batch_before_reading_any_message(monkeypatch):
    """搜索消息前先对 Resident 列表一次性批量鉴权，只读取可见 Resident 的消息

    :design-point:"""
    visible, hidden = "resident_111111111111", "resident_222222222222"
    calls = []
    def authorized(ids, actor, service_actor):
        calls.append((ids, actor, service_actor))
        return [{"resident_id": visible}]
    class Repository:
        def search_messages(self, ids, query, *, project_messages, **options):
            assert calls == [([visible, hidden], "CASE-A", "portal")]
            assert ids == [visible]
            assert project_messages == {}
            assert query == "body" and options == {"page_token": "2", "limit": 3}
            return {"results": []}
    monkeypatch.setattr(resident_protocol.resident_access, "visible_resident_records", authorized)
    monkeypatch.setattr(resident_protocol.resident_conversation_stream, "get_repository", Repository)
    monkeypatch.setattr(resident_protocol, "_target", lambda *_a: pytest.fail("per-Resident resolution"))
    assert resident_protocol.search_conversation_messages([visible, hidden, visible], "CASE-A", "body", page_token="2", limit=3) == {"results": []}


def test_round_headers_keep_visibility_and_skip_unselected_bodies(monkeypatch):
    """按消息身份翻页，重置前或缺失锚点不能回退到最新页，普通消息不装载请求正文。

    :design-point:"""
    from management_portal.execution.agent_data import data_chat
    from management_portal.society_service.resident import conversation_history

    store = AgentDataStore()
    repository = ResidentConversationRepository(None, store)
    rid = "resident_000000000013"
    say(store, rid, "archived", "archived")
    store.record_context_reset(rid, reset_at="2026-10-09T00:00:01Z",
                               actor_ref="CASE-A", trace_position=store.trace_length(rid))
    for i in range(6):
        say(store, rid, f"mid{i}", "正文" * 10000)
    monkeypatch.setattr(conversation_history, "DEFAULT_HISTORY_LIMIT", 2)
    loaded = []
    read = data_chat.read_segment_contents

    def measured(connection, identities):
        loaded.extend(identities)
        return read(connection, identities)

    monkeypatch.setattr(data_chat, "read_segment_contents", measured)
    headers = repository.history.recent_headers
    assert [m["message_id"] for m in headers(rid)] == [f"mid{i}" for i in reversed(range(6))]
    assert [m["message_id"] for m in headers(rid, before_message_id="mid2")] == ["mid1", "mid0"]
    for anchor in ("absent", "archived"):
        assert list(headers(rid, before_message_id=anchor)) == []
    assert repository.public_messages_many([rid], limit=80, interactive_only=True) == {rid: []}
    assert not loaded
    assert set(repository.selected_messages(rid, ["mid1"])) == {"mid1"}
    assert len(loaded) == 1


def test_search_loads_bodies_until_lookahead_and_decorates_only_page(monkeypatch):
    """正文分批匹配，下一页存在即停，只有返回页需要展示信息。

    :design-point:"""
    store = AgentDataStore()
    repo = ResidentConversationRepository(None, store)
    rid = "resident_000000000021"
    for i in range(132):
        say(store, rid, f"m{i:03}", "needle" if i >= 129 else "unrelated")
    bodies, decorated = [], []
    read, decorate = store.chat._bodies, store.chat._decorate

    def measure(connection, rows):
        bodies.extend(rows)
        return read(connection, rows)

    def display(connection, messages):
        decorated.extend(m["message_id"] for m in messages)
        return decorate(connection, messages)

    monkeypatch.setattr(store.chat, "_bodies", measure)
    monkeypatch.setattr(store.chat, "_decorate", display)
    page = repo.search_messages([rid], "needle", limit=1, page_token="1")
    assert decorated == ["m130"]
    assert len(bodies) < 132
    assert page["next_page_token"] == "2"
    bodies.clear()
    assert not repo.search_messages([rid], "missing")["results"]
    assert len(bodies) == 132 and decorated == ["m130"]


def test_search_merges_only_visible_facade_messages_and_skips_question_json():
    """门面投影先于检索，混合翻页保留同身份消息和可见邻居，不检索问题卡片。

    :design-point:"""
    store = AgentDataStore()
    repo = ResidentConversationRepository(None, store)
    plain, facade = "resident_000000000022", "resident_000000000023"
    for mid in ["a", "b", "c", "d"]:
        say(store, plain, mid, "match")
    say(store, plain, "q", 'shown\n```portal-question\n{"title":"private"}\n```\n', role="agent")
    say(store, facade, "secret", "match hidden")
    say(store, facade, "b", "match")
    say(store, facade, "end", "visible")

    def visible(rid, messages):
        assert rid == facade
        return messages[1:]

    def search(query, offset=0):
        return repo.search_messages([facade, plain], query, page_token=str(offset), limit=1,
                                    project_messages={facade: visible})

    assert not search("private")["results"] and not search("hidden")["results"]
    assert search("shown")["results"][0]["message"]["message_id"] == "q"
    pages = [search("match", i) for i in range(5)]
    hits = [p["results"][0] for p in pages]
    assert [(h["resident_id"], h["message"]["message_id"]) for h in hits] == [
        (plain, "d"), (plain, "c"), (facade, "b"), (plain, "b"), (plain, "a")]
    assert hits[2]["previous_message_id"] == "" and hits[2]["next_message_id"] == "end"
    assert [p["next_page_token"] for p in pages] == ["1", "2", "3", "4", ""]
