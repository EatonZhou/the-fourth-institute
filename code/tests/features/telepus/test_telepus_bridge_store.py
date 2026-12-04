"""Telepus bridge state in its PostgreSQL schema (router schema 7).

:module: platform.core
"""
from __future__ import annotations

import pytest

from management_portal.features.telepus.router_store import RouterStore
from tests.support.telepus_bridge_support import telepus_schema  # noqa: F401


def test_existing_chat_survives_concurrent_open_with_unfamiliar_marker(telepus_schema):
    from concurrent.futures import ThreadPoolExecutor

    store = RouterStore(telepus_schema)
    store.upsert_chat_state("chat", portal_actor="ET")
    store.set_meta("schema_version", "unrelated")
    with ThreadPoolExecutor(max_workers=3) as pool:
        states = list(pool.map(lambda _: RouterStore(telepus_schema).get_chat_state("chat"), range(3)))
    assert all(state["portal_actor"] == "ET" for state in states)
    assert store.get_meta("schema_version") == "unrelated"


def test_returned_session_rolls_back_failed_write_and_reuses_connection(telepus_schema):
    store = RouterStore(telepus_schema)
    store.init_schema()
    with pytest.raises(ValueError):
        with store.connect() as connection:
            pid = connection.execute("SELECT pg_backend_pid()").fetchone()[0]
            connection.execute("INSERT INTO meta(key,value) VALUES('test-rollback','pending')")
            raise ValueError("abort")
    with RouterStore(telepus_schema).connect() as connection:
        assert connection.execute("SELECT pg_backend_pid()").fetchone()[0] == pid
        assert not connection.execute("SELECT 1 FROM meta WHERE key='test-rollback'").fetchone()


def test_chat_state_inputs_links_and_documents_round_trip(telepus_schema):
    """Telepus 聊天状态、输入、消息对应、问题会话与按钮载荷读写一致"""
    store = RouterStore(telepus_schema)
    chat = store.upsert_chat_state("chat", telegram_user_id="7", portal_actor="ET", mode="exact",
                                   exact_resident_id="resident_aaaaaaaaaaaa")
    assert (chat["mode"], chat["exact_resident_id"], chat["watch_resident_id"]) == ("exact", "resident_aaaaaaaaaaaa", "")
    store.upsert_chat_state("chat", watch_resident_id="resident_aaaaaaaaaaaa", watch_cursor=5)
    store.watch_cursor("chat", "resident_aaaaaaaaaaaa", 3)  # never moves back
    store.watch_cursor("chat", "resident_bbbbbbbbbbbb", 99)  # not the watched Resident
    assert store.get_chat_state("chat")["watch_cursor"] == 5
    store.rewind_watch_cursor("chat", "resident_aaaaaaaaaaaa", 2)  # after a failed send
    assert store.get_chat_state("chat")["watch_cursor"] == 2
    assert [item["chat_id"] for item in store.watched_chats()] == ["chat"]
    with pytest.raises(ValueError):
        store.upsert_chat_state("chat", mode="router")

    store.record_input("chat", "resident_aaaaaaaaaaaa", "msg_1", 11, excerpt="你好")
    assert store.input("msg_1")["platform_message_id"] == 11
    assert store.linked_message("chat", 11)["message_id"] == "msg_1"
    assert store.linked_message_by_text("chat", "你好")["telegram_message_id"] == 11
    assert [item["excerpt"] for item in store.open_inputs("chat")] == ["你好"]
    store.close_input("msg_1")
    assert store.open_inputs("chat") == []
    store.reopen_input("msg_1")
    assert [item["message_id"] for item in store.open_inputs("chat")] == ["msg_1"]
    assert store.telegram_input_ids("chat", ["msg_1", "msg_2"]) == {"msg_1"}

    assert store.claim_delivery("chat", "reply_1") and not store.claim_delivery("chat", "reply_1")
    store.release_delivery("chat", "reply_1")
    assert store.claim_delivery("chat", "reply_1")
    store.link_message("chat", 21, "resident_aaaaaaaaaaaa", "reply_1")
    assert store.linked_message("chat", 21) == {"resident_id": "resident_aaaaaaaaaaaa", "message_id": "reply_1"}

    session = store.open_question_session(chat_id="chat", resident_id="resident_aaaaaaaaaaaa", source_message_id="reply_1",
                                          answer_message_id="answer_1", questions=[{"title": "Q", "options": ["A"]}],
                                          lendable=True)
    assert store.open_question_session(chat_id="chat", resident_id="resident_aaaaaaaaaaaa", source_message_id="reply_1",
                                       answer_message_id="answer_1", questions=[], lendable=True) is None
    store.update_question_session(session["session_id"], answers={"0": "A"}, telegram_message_id=31)
    assert store.question_session_for_message("chat", 31)["answers"] == {"0": "A"}
    store.drop_question_session(session["session_id"])  # its prompt reached Telegram, so it stays
    assert store.question_session(session["session_id"], "chat") is not None

    token = store.create_callback_token("chat", {"kind": "expand", "n": 2})
    assert store.get_callback_payload("chat", token) == {"kind": "expand", "n": 2}
    attachment = store.create_attachment_delivery(chat_id="chat", telegram_user_id="7", portal_actor="ET",
                                                  source_message_id="m1", attachment={"name": "a.txt"})
    assert store.get_attachment_delivery(chat_id="chat", telegram_user_id="7", portal_actor="ET",
                                         token=attachment)["attachment"] == {"name": "a.txt"}


def test_a_nul_character_in_a_payload_is_still_saved(telepus_schema):
    """Telepus 审计载荷中的 NUL 字符改存为 U+FFFD，记录仍能保存"""
    store = RouterStore(telepus_schema)
    literal = r"C:\notes\u0000\中文.md"
    original = {"nested": [{"key\x00": ["前\x00后", literal]}], "text": literal}
    expected = {"nested": [{"key�": ["前�后", literal]}], "text": literal}
    store.append_audit("message", chat_id="chat", payload=original)
    with store.connect() as connection:
        payload = connection.execute("SELECT payload_json FROM audit_events").fetchone()[0]
    assert payload == expected
    assert original["nested"][0]["key\x00"][0] == "前\x00后"
