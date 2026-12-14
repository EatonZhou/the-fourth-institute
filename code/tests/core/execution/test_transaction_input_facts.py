"""
:module: execution.scheduled-triggered
"""
import psycopg

from management_portal.execution import execution_inputs
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.transaction_facts import InputFacts
from tests.support.agent_data_store_test_support import AT, _chat


AGENT = "resident_a17118412345"


def _statements(monkeypatch, connection):
    statements = []
    execute = psycopg.Connection.execute

    def counted(raw, query, *args, **kwargs):
        if raw is connection.raw:
            statements.append(str(query))
        return execute(raw, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    return statements


def test_new_input_on_current_projection_uses_one_statement(monkeypatch):
    """同一接纳事务内，未出现的输入一次查询即可判定，重复读取复用结果。"""
    store = AgentDataStore()
    store.display_chat_message(AGENT, _chat("shown", "user", "first", author_id="CASE-A"))
    with store.database.transaction() as connection:
        connection.execute("SET LOCAL search_path=pg_catalog")
        facts = InputFacts(connection)
        statements = _statements(monkeypatch, connection)
        assert facts.chat_message(AGENT, "new") is None
        assert facts.chat_message(AGENT, "new") is None
        assert len(statements) == 1
        statements.clear()
        assert not facts.has_message(AGENT, "new")
        assert len(statements) == 1
        assert connection.execute("SHOW search_path").fetchone()[0] == "pg_catalog"


def test_input_visibility_respects_group_ownership_notices_and_reset():
    """组合来源仅用于查重，不能跨轨迹认领，普通消息与通知遵守清空边界。"""
    store = AgentDataStore()
    other = "resident_b17118412345"
    store.ensure_agent(other)
    for mid in ("one", "two", "group"):
        group = store.display_chat_message(AGENT, _chat(mid, "user", mid, author_id="CASE-A"))
    store.merge_message_group(AGENT, ["one", "two"], group["segment_id"])
    store.display_chat_message(AGENT, {
        "message_id": "notice", "role": "agent", "created_at": AT,
        "content_parts": [{"type": "native_turn", "status": "completed"}],
    })
    expected = {mid: store.chat_message(AGENT, mid) for mid in ("group", "notice")}
    assert all(expected.values())
    with store.database.transaction() as connection:
        connection.execute("SET LOCAL search_path=pg_catalog")
        facts = InputFacts(connection)
        assert facts.has_message(AGENT, "one")
        assert facts.chat_message(AGENT, "one") is None
        assert not facts.has_message(other, "one")
        for mid, message in expected.items():
            assert facts.chat_message(AGENT, f" {mid} ") == message
        assert connection.execute("SHOW search_path").fetchone()[0] == "pg_catalog"
    store.clear_chat(AGENT, actor_ref="CASE-A")
    with store.database.transaction() as connection:
        facts = InputFacts(connection)
        assert all(facts.chat_message(AGENT, mid) is None for mid in expected)


def test_input_miss_on_stale_projection_repairs_inside_callers_transaction():
    """投影落后时先在调用事务内修复，不能把缺失的位置判成新输入。"""
    store = AgentDataStore()
    store.display_chat_message(AGENT, _chat("old", "user", "original", author_id="CASE-A"))
    expected = store.chat_message(AGENT, "old")
    trace = store.trace_sequence_id(AGENT)
    with store.database.transaction() as connection:
        connection.execute("DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s)", (trace,))
        connection.execute("UPDATE sequences SET updated_by_actor_ref='older-writer' WHERE sequence_id=%s", (trace,))
        assert InputFacts(connection).chat_message(AGENT, "old") == expected
        assert connection.execute(
            "SELECT projected_chat_revision=chat_revision FROM sequences WHERE sequence_id=%s", (trace,),
        ).fetchone()[0]


def test_execution_input_facts_in_admission_transaction(monkeypatch):
    """执行的输入引用在同一快照内按接纳时间、消息 ID 稳定排列，包含尚未提交的输入。"""
    store = AgentDataStore()
    identity = "execution-input-facts"
    store.begin_execution(execution_id=identity, agent_id=AGENT, actor_ref="CASE-A", provider="codex", started_at=AT)
    assert store.execution(identity)["inputs"] == []
    with store.database.transaction() as connection:
        execution_inputs.attach_in(connection, identity, [
            {"message_id": "z", "role": "info", "accepted_at": "2026-08-23T08:00:00.000001+08:00"},
            {"message_id": "b", "role": "member", "accepted_at": AT},
            {"message_id": "a", "role": "primary", "accepted_at": AT},
        ])
        expected = execution_inputs.read_in(connection, identity)
        statements = _statements(monkeypatch, connection)
        assert store.execution(identity)["inputs"] == expected
        assert len(statements) == 1
        connection.execute("SET LOCAL search_path=pg_catalog")
        facts = InputFacts(connection)
        statements.clear()
        assert facts.execution(identity) == {"agent_id": AGENT, "status": "running", "inputs": expected}
        assert facts.execution(identity)["inputs"] == expected
        assert len(statements) == 1
        assert facts.execution("unknown") is None
        assert connection.execute("SHOW search_path").fetchone()[0] == "pg_catalog"


def test_binding_and_running_execution_read_current_provider_evidence(monkeypatch):
    """当前绑定和接纳证据一次读取。运行中执行的公开字段与执行详情对应。"""
    store = AgentDataStore()
    session = store.ensure_provider_session(
        provider="codex", backend_route_id="zero", backend_session_id="current-facts",
        agent_id=AGENT, actor_ref="CASE-A",
    )
    session_ref = session["provider_session_ref"]
    store.bind_provider_session("current", session_ref)
    identity = "execution-binding"
    store.begin_execution(execution_id=identity, agent_id=AGENT, actor_ref="CASE-A", provider="codex", started_at=AT)
    store.bind_execution_provider_session(identity, provider_session_ref=session_ref)
    store.record_input_acceptance(identity, agent_id=AGENT, provider_turn_id="turn-facts")
    with store.database.transaction() as connection:
        statements = _statements(monkeypatch, connection)
        assert store.binding_has_accepted_input("current", agent_id=AGENT)
        assert len(statements) == 1
        record = store.execution(identity)
        running = next(row for row in store.running_executions() if row["execution_id"] == identity)
        assert running == {key: record[key] for key in running}
