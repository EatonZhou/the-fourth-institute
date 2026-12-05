"""Optional Chat annotations cannot break conversations or caller transactions.

:module: resident.conversation
:importance: P1
:design: decision_b1ab45c4b3ec
"""
from __future__ import annotations

import pytest
from psycopg import OperationalError

from management_common.postgres.database import PostgresConnection
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service import execution_client
from tests.support.execution_layer_test_support import bind_test_execution_owner
from management_portal.society_service.resident.conversation_records import immutable_message_fields, message_for_storage, message_from_storage, protocol_message


AT = "2026-11-10T00:00:00Z"


def _conversation(store, suffix, *, input_variant=None, earlier_final=False, model="recorded-model"):
    agent_id = f"resident_{suffix}"
    execution_id = f"execution_{suffix}"
    store.ensure_agent(agent_id)
    store.begin_execution(execution_id=execution_id, agent_id=agent_id,
                          actor_ref="sample_admin", provider="codex", started_at=AT)
    entries = [(f"input_{suffix}", "user", "question", "user_message")]
    if earlier_final:
        entries.append((f"early_{suffix}", "agent", "first reply", "final_answer"))
    entries.append((f"answer_{suffix}", "agent", f"answer {suffix}", "commentary" if earlier_final else "final_answer"))
    for message_id, role, content, kind in entries:
        segment_id = store.put_segment(
            segment_type="input" if role == "user" else "model", content=content,
            created_by_agent_id=agent_id, execution_id=execution_id if role == "agent" else "",
            metadata={"kind": kind, "message": {
                "message_id": message_id, "role": role, "created_at": AT,
                "author_id": "sample_admin" if role == "user" else agent_id,
                **({"execution_id": execution_id, "reply_to_message_id": f"input_{suffix}",
                    **({"usage": {"input_tokens": 999, "input_variant": input_variant}} if input_variant else {})} if role == "agent" else {}),
            }},
        )
        store.append_agent_segments(agent_id, [segment_id], actor_ref="sample_admin")
    session = store.ensure_provider_session(provider="codex", backend_route_id="one",
        backend_session_id=f"session_{suffix}", agent_id=agent_id, actor_ref="sample_admin")
    store.bind_execution_provider_session(execution_id, provider_session_ref=session["provider_session_ref"])
    store.finish_execution(execution_id, status="completed", usage={
        "input_tokens": 3, "output_tokens": 2, "model": model,
    })
    return agent_id


def _break_annotation_query(monkeypatch):
    original = PostgresConnection.execute

    def broken(connection, statement, parameters=None, **kwargs):
        if statement.startswith("SELECT e.execution_id,e.usage_json,e.final_message_id"):
            # A real PostgreSQL error, including its aborted-transaction effect.
            statement = "SELECT e.request_json FROM executions e WHERE e.execution_id=ANY(%s) AND e.final_message_id=ANY(%s)"
        return original(connection, statement, parameters, **kwargs)

    monkeypatch.setattr(PostgresConnection, "execute", broken)


@pytest.mark.parametrize("transaction_kind", ["snapshot", "transaction"])
def test_annotation_sql_failure_preserves_chats_and_caller_transaction(monkeypatch, caplog, transaction_kind):
    """附加查询缺列时正文、批量对话、分页与调用者的事务继续有效"""
    store = AgentDataStore()
    agents = [_conversation(store, suffix) for suffix in ("first", "second")]
    with monkeypatch.context() as faults:
        _break_annotation_query(faults)
        with getattr(store.database, transaction_kind)() as connection:
            if transaction_kind == "transaction":
                connection.execute("CREATE TABLE annotation_probe (key text, value text)")
                connection.execute("INSERT INTO annotation_probe(key,value) VALUES('annotation_test','kept')")
            messages = store.read_chat_messages_many(agents)
            for agent_id in agents:
                question, answer = messages[agent_id]
                assert question["content_parts"] == [{"type": "text", "text": "question"}]
                assert "execution_annotations_status" not in question
                assert answer["content_parts"] == [{"type": "text", "text": f"answer {agent_id.removeprefix('resident_')}"}]
                assert answer["execution_annotations_status"] == "unavailable"
                assert "usage" not in answer
                assert "generation_source" not in answer
                assert answer["reply_to_message_id"].startswith("input_")
                assert answer["conversation_position"]["resident_id"] == agent_id
            page = store.read_chat_message_page(agents[0], limit=1)
            assert page["messages"][0]["message_id"] == "answer_first"
            assert page["next_before_ordinal"] is not None
            assert connection.execute("SELECT 1 AS usable").fetchone()["usable"] == 1
            if transaction_kind == "transaction":
                assert connection.execute("SELECT value FROM annotation_probe WHERE key='annotation_test'").fetchone()["value"] == "kept"
    assert "Chat execution annotations unavailable" in caplog.text
    assert "UndefinedColumn" in caplog.text
    with store.database.read() as connection:
        if transaction_kind == "transaction":
            assert connection.execute("SELECT value FROM annotation_probe WHERE key='annotation_test'").fetchone()["value"] == "kept"
        columns = connection.execute("SELECT * FROM executions LIMIT 0").description
        assert "request_json" not in {column.name for column in columns}
    # Recovery reads the current facts; no error is stored or cached as a message.
    recovered = store.read_chat_messages(agents[0])[-1]
    assert "execution_annotations_status" not in recovered
    assert recovered["usage"]["input_tokens"] == 3
    assert recovered["generation_source"] == {
        "execution_id": "execution_first", "provider": "codex", "account_id": "one",
        "model": "recorded-model", "model_evidence": "provider_reported",
    }


def test_bad_execution_annotations_leave_other_messages_and_protocol_readable(caplog):
    """单条执行的坏用量仅降级该执行，状态可呈现且不进入消息事实和身份"""
    store = AgentDataStore()
    agents = [_conversation(store, suffix) for suffix in ("bad", "good")]
    store.database.write(lambda connection: connection.execute(
        "UPDATE executions SET usage_json='[]' WHERE execution_id='execution_bad'"))
    messages = store.read_chat_messages_many(agents)
    bad = messages[agents[0]][-1]
    good = messages[agents[1]][-1]
    assert bad["execution_annotations_status"] == "unavailable"
    assert bad["content_parts"] == [{"type": "text", "text": "answer bad"}]
    assert "execution_annotations_status" not in good
    assert good["usage"]["output_tokens"] == 2
    assert good["generation_source"]["model"] == "recorded-model"
    public = message_from_storage(bad)
    assert public["execution_annotations_status"] == "unavailable"
    assert protocol_message(public)["execution_annotations_status"] == "unavailable"
    assert "execution_annotations_status" not in message_for_storage(public)
    healthy = {key: value for key, value in public.items() if key != "execution_annotations_status"}
    assert immutable_message_fields(public) == immutable_message_fields(healthy)
    assert "Chat execution annotations invalid for execution_bad" in caplog.text


def test_replay_of_a_message_shown_with_execution_usage_keeps_its_identity():
    """读取时附上的执行用量不属于消息身份，按原样重放这条消息不被判为冲突"""
    from management_portal.society_service.resident.conversation_messages import validate_stored_message_identity

    store = AgentDataStore()
    agent = _conversation(store, "replayed")
    stored = store.chat_message(agent, "answer_replayed")
    assert stored["usage"]["output_tokens"] == 2
    assert stored["generation_source"]["execution_id"] == "execution_replayed"
    # The writer retries with the message it first wrote, before any Execution usage existed.
    written = protocol_message({key: value for key, value in message_from_storage(stored).items()
                                if key not in {"usage", "generation_source"}})
    written.pop("activated_at", None)
    public = validate_stored_message_identity(lambda *_: [], stored, written)
    assert public["message_id"] == "answer_replayed"
    assert immutable_message_fields(public) == immutable_message_fields(written)


def test_required_message_content_failure_is_not_hidden(monkeypatch):
    """正文读取失败继续报错，不伪装成空会话或成功快照"""
    from management_portal.execution.agent_data import data_chat as agent_data_chat

    store = AgentDataStore()
    agent_id = _conversation(store, "required")

    def unavailable(*args):
        raise OperationalError("message content unavailable")

    monkeypatch.setattr(agent_data_chat, "message_contents", unavailable)
    with pytest.raises(OperationalError, match="message content unavailable"):
        store.read_chat_messages(agent_id)


def test_annotation_failure_preserves_complete_resident_snapshot(monkeypatch):
    """附加查询失败时聊天快照仍带正文、状态、队列及历史位置"""
    from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
    from management_portal.society_service.state_store import LineageDataStore
    from tests.support.database_test_support import register_owned_workspace

    store = AgentDataStore()
    agent_id = _conversation(store, "111111111111")
    repository = ResidentConversationRepository(LineageDataStore(), store)
    repository.state_store.database.write(lambda connection: connection.execute(
        "INSERT INTO residents(resident_id,title,owned_workspace_id) VALUES (%s,%s,%s)",
        (agent_id, "Chat fixture", register_owned_workspace(connection, agent_id)),
    ))
    _break_annotation_query(monkeypatch)
    snapshot = repository.snapshot(agent_id, history_limit=1)
    assert snapshot["resident_id"] == agent_id
    assert snapshot["messages"][0]["content_parts"] == [{"type": "text", "text": "answer 111111111111"}]
    assert snapshot["messages"][0]["execution_annotations_status"] == "unavailable"
    assert snapshot["next_page_token"]
    assert isinstance(snapshot["state"], dict)
    assert isinstance(snapshot["queue"], dict)


def test_input_variant_survives_durable_chat_annotation_and_protocol():
    receipt = {"selected": "full", "reason": "native_config_requires_observation", "prompt_chars": 123}
    store = AgentDataStore()
    agent = _conversation(store, "variant_receipt", input_variant=receipt)
    for answer in (store.read_chat_messages(agent)[-1],
                   store.read_chat_messages_many([agent])[agent][-1],
                   store.read_chat_message_page(agent, limit=1)["messages"][0]):
        assert answer["usage"]["input_variant"] == receipt
        assert answer["usage"]["input_tokens"] == 3
        assert protocol_message(answer)["usage"]["input_variant"] == receipt


def test_completion_details_read_on_last_model_item_across_pages_and_replays(tmp_path, monkeypatch, request):
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    store = AgentDataStore()
    agent = _conversation(store, "details", earlier_final=True)
    response = {"id": "native-result"}
    receipt = {"selected": "full"}
    assert "provider_response" not in store.read_chat_messages(agent)[-1]
    for _ in range(2):
        execution_client.agent_data.record_completion_details("execution_details", provider_response=response, input_variant=receipt)
    with pytest.raises(ValueError, match="different facts"):
        execution_client.agent_data.record_completion_details("execution_details", provider_response={"id": "changed"}, input_variant=receipt)

    page = store.read_chat_message_page(agent, limit=1)
    last = page["messages"][0]
    assert last["message_id"] == "answer_details"
    assert last["provider_response"] == response
    assert last["usage"]["input_variant"] == receipt
    assert last["usage"]["input_tokens"] == 3
    assert message_from_storage(last)["content_parts"][-1]["artifact_id"] == "answer_details:provider_response"
    earlier = store.read_chat_message_page(agent, before_ordinal=page["next_before_ordinal"], limit=1)["messages"][0]
    assert earlier["message_id"] == "early_details"
    assert "provider_response" not in earlier and "usage" not in earlier


def test_input_usage_includes_predecessor_without_reply_and_excludes_independent_retry():
    """原输入的用量包含没有回复的前序执行；独立尝试另计。"""
    store = AgentDataStore()
    agent = _conversation(store, "chain")
    with store.database.transaction() as connection:
        for index, (identity, status, tokens) in enumerate((
            ("independent", "failed", 100), ("first", "failed", 7), ("second", "completed", 3),
        )):
            at = f"2026-11-10T00:00:0{index}Z"
            connection.execute(
                "INSERT INTO executions(execution_id, agent_id, actor_ref,provider,provider_turn_id,created_at,status,usage_json) "
                "VALUES (%s,%s,'sample_admin','codex','',%s,%s,jsonb_build_object('total_tokens',%s::int))",
                (identity, agent, at, status, tokens),
            )
            connection.execute("INSERT INTO execution_inputs VALUES (%s,'input_chain','primary',%s)", (identity, at))
        from management_portal.execution.agent_data.execution_facts import put_fact
        put_fact(connection, "second", kind="execution_continuation", created_at=at, data={"predecessor_execution_id": "first"})
    message = store.read_chat_messages(agent)[0]
    assert message_from_storage(message)["input_execution_usage"] == {
        "total": {"total_tokens": 10},
        "executions": [
            {"execution_id": "first", "status": "failed", "usage": {"total_tokens": 7}},
            {"execution_id": "second", "status": "completed", "usage": {"total_tokens": 3}},
        ],
    }

def test_model_falls_back_to_request_when_provider_reports_no_model():
    store = AgentDataStore()
    agent = _conversation(store, "requestmodel", model="")
    store.record_completion_details("execution_requestmodel", provider_response=None, input_variant=None,
                              requested_model="requested-model")
    source = store.read_chat_messages(agent)[-1]["generation_source"]
    assert (source["model"], source["model_evidence"]) == ("requested-model", "execution_request")


def test_page_decorations_reuse_committed_facts_and_refresh_execution():
    from unittest.mock import patch
    from management_common.state.notifications import generations
    from management_common.state.registry import install_notifications
    from management_portal.execution.state import AGENT_CACHE
    from tests.core.management_common.test_state_cache_callers import observed, until

    store = AgentDataStore()
    agent = _conversation(store, "warm")
    db = store.database
    with db.transaction() as c:
        install_notifications(c, (AGENT_CACHE,))
    clock = generations(db.dsn)
    key = db.schema + ":chat_execution:execution_warm"
    until(lambda: clock.snapshot(key))
    page = lambda: store.read_chat_message_page(agent, limit=2)["messages"]
    first = page()
    with patch.object(store.chat, "_apply_decorations", side_effect=AssertionError("warm page reloaded")):
        first[-1]["usage"]["model"] = "caller mutation"
        assert page()[-1]["usage"]["model"] == "recorded-model"
    with observed(clock, key), db.transaction() as c:
        c.execute("UPDATE executions SET usage_json=jsonb_set(usage_json,'{model}',to_jsonb(%s::text)) "
                  "WHERE execution_id='execution_warm'", ("updated-model",))
    assert page()[-1]["usage"]["model"] == "updated-model"


def test_large_overlapping_page_decorates_only_new_messages_after_append(monkeypatch):
    from management_common.state.notifications import generations
    from management_common.state.registry import install_notifications
    from management_portal.execution.state import AGENT_CACHE
    from tests.core.management_common.test_state_cache_callers import observed, until

    store = AgentDataStore()
    owner = "resident_large_page"

    def append(mid):
        store.display_chat_message(owner, {"message_id":mid, "role":"user", "author_id":"alice",
                                          "content_parts":[{"type":"text", "text":mid}]})

    for i in range(130):
        append(f"large-{i}")
    db = store.database
    with db.transaction() as c:
        install_notifications(c, (AGENT_CACHE,))
    clock = generations(db.dsn)
    key = db.schema + ":chat_position:large-new"
    until(lambda: clock.snapshot(key))
    page = lambda: store.read_chat_message_page(owner, limit=130)["messages"]
    assert len(page()) == 130
    with observed(clock, key):
        append("large-new")
    calls = []
    apply = store.chat._apply_decorations

    def counted(connection, messages):
        calls.extend(m["message_id"] for m in messages)
        return apply(connection, messages)

    monkeypatch.setattr(store.chat, "_apply_decorations", counted)
    assert page()[-1]["message_id"] == "large-new"
    # Hash-bucket collisions in the notification clock can invalidate a few
    # unrelated objects as well. They must never force the entire page cold.
    assert "large-new" in calls and len(calls) < 10
