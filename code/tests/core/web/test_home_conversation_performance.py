"""Bound Home index assembly; all identities and receipts use isolated PostgreSQL.

:importance: P1


:module: platform.core
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from management_common.postgres.database import PostgresConnection
from management_portal.web import serve_management_portal as portal
from management_portal.web import native_view_isa, web_inbox, web_isa
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.society_service_test_support import _install_isolated_portal_access, publish_registered_lineage_members
from tests.support.agent_conversation_index_backend_test_support import _lineage_definition
from tests.support.agent_data_store_test_support import _chat
from tests.support.execution_layer_test_support import bind_test_execution_owner


def _conversations(monkeypatch, tmp_path, request, count):
    actor = "home-perf-isolated-viewer"
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    _install_isolated_portal_access(monkeypatch)
    ids = [f"resident_{i + 1:012x}" for i in range(count)]
    definition = _lineage_definition("lineage_123456789abc", [])
    definition["created_by"] = actor
    lineage_aggregate.lineage_catalog_store().upsert(definition)
    publish_registered_lineage_members({**definition,
        "nodes": [{"id": rid, "title": rid} for rid in ids]}, actor)
    data = AgentDataStore()
    for i, rid in enumerate(ids):
        data.display_chat_message(rid, _chat(
            f"request-{i}", "user", "isolated fixture", author_id=actor,
        ))
    return actor, ids


@pytest.mark.parametrize("count", [4, 50])
def test_page_residents_are_not_hydrated_again_for_overlapping_pins(monkeypatch, tmp_path, request, count):
    """置顶的 Resident 已在当前页时复用对话投影，批量读取已绑定的头像

    :importance: P2"""
    actor, ids = _conversations(monkeypatch, tmp_path, request, count)
    # Initialize cold readers and portraits before timing a repeat read.
    head = web_inbox._agent_conversation_payload(actor)
    assert {entry["resident_id"] for entry in head["entries"]} == set(ids)
    for rid in ids[:10]:
        web_inbox.conversation_read_state.set_pinned(actor, "resident:" + rid, True)
    redundant = []
    original = web_inbox.agent_conversation_index_backend.build_entries
    def track(actor, resident_ids=None):
        redundant.extend(resident_ids or [])
        return original(actor, resident_ids=resident_ids)
    monkeypatch.setattr(web_inbox.agent_conversation_index_backend, "build_entries", track)
    avatar_reads = 0
    execute = PostgresConnection.execute

    def count_reads(conn, statement, *args, **kwargs):
        nonlocal avatar_reads
        if "FROM avatars " in statement:
            avatar_reads += 1
            assert "image" not in statement
        return execute(conn, statement, *args, **kwargs)

    monkeypatch.setattr(PostgresConnection, "execute", count_reads)
    start = time.perf_counter()
    result = native_view_isa.conversation_page(SimpleNamespace(caller=actor, arguments={}))
    print(json.dumps({"environment": "isolated-pg", "actor": actor, "count": count,
        "avatar_reads": avatar_reads,
        "overlapping_pins": min(count, 10), "redundant_residents": redundant,
        "elapsed_ms": round((time.perf_counter()-start)*1000, 3)}))
    assert {entry["resident_id"] for entry in result["entries"]} == set(ids)
    assert sum(entry["pinned"] for entry in result["entries"]) == min(count, 10)
    assert result["ready"] and not result["refreshing"] and not result["error"]
    assert redundant == [], "on-page pins must reuse this request's authorized projection"
    assert {item["key"]: item["sprite_index"] for item in result["entries"]} == {
        item["key"]: item["sprite_index"] for item in head["entries"]
    }
    assert avatar_reads == 1


def test_targeted_mailbox_uses_one_viewer_snapshot(monkeypatch, tmp_path, request):
    """定向 GetMailbox 只读取一次观看者状态，保留当前用户的置顶和未读版本。"""
    actor, ids = _conversations(monkeypatch, tmp_path, request, 2)
    key = "resident:" + ids[0]
    for i in range(80):
        web_inbox.conversation_read_state.set_read(actor, f"notification:other:{i}", unread_value=True)
    web_inbox.conversation_read_state.set_pinned(actor, key, True)
    web_inbox.conversation_read_state.set_read(actor, key, unread_value=True)
    calls = []
    read_actor, mailbox_state = web_inbox.reads.read_actor, web_inbox.reads.mailbox_state

    def track_actor(*args, **kwargs):
        rows = read_actor(*args, **kwargs)
        calls.append(("actor", len(rows)))
        return rows

    def track_mailbox(*args, **kwargs):
        state = mailbox_state(*args, **kwargs)
        calls.append(("mailbox", len(state["rows"])))
        return state

    monkeypatch.setattr(web_inbox.reads, "read_actor", track_actor)
    monkeypatch.setattr(web_inbox.reads, "mailbox_state", track_mailbox)
    monkeypatch.setattr(web_isa, "_access", lambda: SimpleNamespace(user=lambda who: {"configured": who == actor}))
    arguments = {"user_id": actor, "related_resident_id": ids[0]}
    mailbox = web_isa.get_user_mailbox(SimpleNamespace(caller=actor, argument=arguments.get))
    print(json.dumps({"environment": "isolated-pg", "targeted_viewer_reads": calls}))
    item, = mailbox["items"]
    assert item["key"] == key and item["pinned"] and item["unread"]
    assert item["version"] == str(item["read_revision"]) and item["read_revision"] > 0
    assert mailbox["unread_count"] == 1
    assert calls == [("mailbox", 81)]


def _entry(rid):
    return {"key": "resident:" + rid, "resident_id": rid, "kind": "resident-main",
            "title": rid, "updated_at": "2026-10-01T00:00:00Z", "cursor": 7}


def test_global_summary_counts_page_once_and_adds_only_visible_older_rows(monkeypatch):
    """首页和角标共用分类，页外无权限、静音和已清除的未读按原规则过滤。"""
    index = web_inbox.agent_conversation_index_backend
    actor = "home-perf-viewer"
    ids = [f"resident_{i:012x}" for i in range(54)]
    visible, muted, hidden, cleared = ids[50:]
    head = [_entry(rid) for rid in ids[:50]]
    monkeypatch.setattr(index, "build_entries_page", lambda *a, **kw: {
        "entries": head, "paged": True, "next_page_token": "older",
    })
    monkeypatch.setattr(web_inbox.mailbox_sources, "entries", lambda who: [])
    for rid in (ids[0], visible, muted, hidden, cleared):
        web_inbox.conversation_read_state.set_read(actor, "resident:" + rid, unread_value=True)
    web_inbox.conversation_read_state.set_muted(actor, "resident:" + muted, True)
    web_inbox.conversation_read_state.dismiss(actor, {"resident:" + cleared: "2026-10-02T00:00:00Z"})
    web_inbox.conversation_read_state.set_read(actor, "resident:" + cleared, unread_value=True)

    def activity(who, candidates):
        assert who == actor and set(candidates) == {visible, muted, hidden, cleared}
        return {"residents": [{"resident_id": rid, "actor_addressed_at": "2026-10-01",
                               "activity_at": "2026-10-01"} for rid in candidates if rid != hidden]}

    monkeypatch.setattr(index, "get_society_service", lambda: SimpleNamespace(
        resident=SimpleNamespace(list_resident_conversation_activity=activity)))
    classified = []
    classify = index.section_of

    def track(item, **kwargs):
        classified.append(item["key"])
        return classify(item, **kwargs)

    monkeypatch.setattr(index, "section_of", track)
    page = native_view_isa.conversation_page(SimpleNamespace(caller=actor, arguments={}))
    summary = page["mailbox_summary"]
    print(json.dumps({"environment": "isolated-pg", "classifications_after_page": len(classified)}))
    assert page["next_cursor"] == "older"
    assert page["sections"]["conversation"] == {"count": 50, "unread_count": 1}
    assert summary["sections"]["conversation"] == {"count": 52, "unread_count": 2}
    assert [item["resident_id"] for item in summary["entries"]] == [ids[0], visible]
    assert page["unread_count"] == summary["unread_count"] == 2
    assert len(classified) <= 52


def test_off_page_pins_load_without_writing_missing_targets(monkeypatch):
    """当前页之外的置顶对话仍加载，列表只过滤未返回的目标"""
    actor, other = "home-perf-viewer", "home-perf-other"
    on_page, older, no_chat, hidden, deleted = [f"resident_{i:012x}" for i in range(1, 6)]
    for rid in (on_page, older, no_chat, hidden, deleted):
        web_inbox.conversation_read_state.set_pinned(actor, "resident:" + rid, True)
    web_inbox.conversation_read_state.set_pinned(other, "resident:" + hidden, True)
    web_inbox.conversation_read_state.set_read(actor, "resident:" + older, unread_value=True)
    monkeypatch.setattr(web_inbox.agent_conversation_index_backend, "build_entries_page",
        lambda who, **options: {"entries": [_entry(on_page)], "paged": True,
                               "page_size": 1, "next_page_token": "older-page"})
    monkeypatch.setattr(web_inbox.mailbox_sources, "entries", lambda who: [])
    calls = []
    def pinned(who, resident_ids):
        ids = resident_ids
        calls.append((who, set(ids)))
        # The authorized source confirms absent/forbidden targets by omission,
        # while a visible node with no Chat still has its pin entry.
        return [_entry(rid) for rid in ids if rid in {older, no_chat}]
    monkeypatch.setattr(web_inbox.agent_conversation_index_backend, "build_entries", pinned)
    monkeypatch.setattr(web_inbox.agent_conversation_index_backend, "unread_resident_entries",
        lambda who, state, **kwargs: [])
    result = web_inbox._agent_conversation_payload(actor, page_size=1)
    assert calls == [(actor, {older, no_chat, hidden, deleted})]
    assert {e["resident_id"] for e in result["entries"]} == {on_page, older, no_chat}
    assert result["next_page_token"] == "older-page" and result["page_size"] == 1
    assert result["unread_count"] == result["mailbox_summary"]["unread_count"] == 1
    assert set(web_inbox.conversation_read_state.load(actor)["pinned_keys"]) == {
        "resident:" + rid for rid in (on_page, older, no_chat, hidden, deleted)}
    assert web_inbox.conversation_read_state.load(other)["pinned_keys"] == ["resident:" + hidden]

def test_complete_mailbox_ignores_receipts_without_a_list_row(monkeypatch):
    index = web_inbox.agent_conversation_index_backend
    rows = {f"resident:resident_{i:012x}": {"unread": True, "read_revision": i} for i in range(9)}
    monkeypatch.setattr(web_inbox.reads, "mailbox_state", lambda actor, keys: {"rows": rows, "pinned_keys": []})
    monkeypatch.setattr(index, "build_entries_page", lambda *args, **kw: {"entries": [], "paged": True, "next_page_token": ""})
    monkeypatch.setattr(web_inbox.mailbox_sources, "entries", lambda actor: [])
    monkeypatch.setattr(index, "unread_resident_entries", lambda *args, **kw: pytest.fail("complete list has no off-page entries"))
    for _ in range(2):
        result = web_inbox._agent_conversation_payload("viewer")
        assert result["entries"] == result["mailbox_summary"]["entries"] == []
        assert result["unread_count"] == 0


def test_mailbox_projects_only_unique_display_rows(monkeypatch):
    """会话列表只为可展示且尚未读取的 Resident 批量查询状态。"""
    from management_portal.web.views import conversation_index_projection as projection

    calls = []
    at = "2026-10-01T00:00:00Z"
    def states(actor, ids):
        calls.append(ids)
        return {rid: {"cursor": 9} for rid in ids}
    monkeypatch.setattr(projection, "resident_state_snapshots", states)
    monkeypatch.setattr(projection, "get_avatars", lambda ids: {rid: {} for rid in ids})
    payload = {"residents": [
        {"resident_id": "a", "actor_addressed_at": at, "family_residents_preview": [
            {"resident_id": "b", "actor_last_user_message_at": at},
            {"resident_id": "silent"},
            {"resident_id": "c", "actor_last_user_message_at": at},
        ]},
        {"resident_id": "b", "actor_last_user_message_at": at},
        {"resident_id": "empty"},
    ]}
    rows = projection.resident_entries("viewer", payload, known_states={"a": {"cursor": 7}})
    assert calls == [["c", "b"]]
    assert [(row["resident_id"], row["cursor"]) for row in rows] == [("a", 7), ("c", 9), ("b", 9)]


def test_pins_without_conversations_use_batch_projections(monkeypatch):
    """未交谈的置顶项共用三次批量读取，不读取工作区或发送权限。"""
    from management_portal.web.views import conversation_index_projection as projection

    calls = []
    ids = [f"resident_{i:012x}" for i in range(50)]
    def identities(targets, actor):
        calls.append(("identity", actor, len(targets)))
        return [{"resident_id": rid, "title": rid} for rid in targets[:-1]]
    def states(targets, actor):
        calls.append(("state", actor, len(targets)))
        return {"items": [{"resident_id": rid, "cursor": 7} for rid in targets]}
    def avatars(targets):
        result = {rid: {} for rid in targets}
        calls.append(("avatar", len(result)))
        return result
    api = SimpleNamespace(list_resident_mailbox_identities=identities, get_resident_list_states=states)
    monkeypatch.setattr(projection, "get_society_service", lambda: SimpleNamespace(resident=api))
    monkeypatch.setattr(projection, "get_avatars", avatars)
    rows = projection.resident_pin_entries("viewer", ids)
    assert [row["resident_id"] for row in rows] == ids[:-1]
    assert calls == [("identity", "viewer", 50), ("state", "viewer", 49), ("avatar", 49)]


def test_real_pin_projection_skips_workspace_and_send_controls(monkeypatch, tmp_path, request):
    """用隔离的已登记节点核对置顶展示无需发送权限和工作区。"""
    from management_portal.society_service.resident import protocol
    from management_portal.web.views import conversation_index_projection as projection

    actor, ids = _conversations(monkeypatch, tmp_path, request, 4)
    def unexpected(*args, **kwargs):
        pytest.fail("Mailbox rows must not assemble a Resident workspace or send controls")
    monkeypatch.setattr(protocol, "_workspace_views", unexpected)
    monkeypatch.setattr(protocol, "_with_conversation_controls", unexpected)
    rows = projection.resident_pin_entries(actor, [*ids, "resident_eeeeeeeeeeee"])
    assert [row["resident_id"] for row in rows] == ids
    assert all(row["title"] == row["resident_id"] and row["resident_id"] in row["url"] for row in rows)
