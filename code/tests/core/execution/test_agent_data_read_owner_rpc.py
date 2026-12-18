"""Society reads the authorized Chat view through the Execution owner.

:module: execution.service
"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from tests.support.resident_execution_test_support import resident_record  # noqa: F401

import pytest

from management_portal.execution.service_rpc import agent_data_chat_read
from management_portal.society_service import execution_client


def test_society_creates_execution_client_without_loading_server():
    subprocess.run(
        [sys.executable, '-c',
         'import sys\n'
         'from management_portal.society_service import execution_client\n'
         'execution_client.service()\n'
         'assert "management_portal.execution.service" not in sys.modules'],
        cwd=Path(__file__).resolve().parents[3], check=True,
    )


def test_agent_data_chat_read_routes_allowlisted_read_without_changing_page_result():
    expected = {"messages": [{"message_id": "m1"}], "ordinals": [8], "next_before_ordinal": 8}
    calls = []

    class AgentData:
        def read_chat_message_page(self, resident_id, *, before_ordinal, limit):
            calls.append((resident_id, before_ordinal, limit))
            return expected

    result = agent_data_chat_read(SimpleNamespace(agent_data=AgentData()), {
        "method": "read_chat_message_page", "args": ["resident_test"],
        "kwargs": {"before_ordinal": 9, "limit": 1},
    })
    assert result == expected
    assert calls == [("resident_test", 9, 1)]


def test_agent_data_chat_read_rejects_non_read_method():
    with pytest.raises(ValueError, match="Unsupported AgentData Chat read"):
        agent_data_chat_read(SimpleNamespace(agent_data=object()), {
            "method": "reset_provider_context", "args": [], "kwargs": {},
        })


def test_society_chat_read_port_uses_signed_execution_rpc(monkeypatch):
    calls = []
    expected = {"messages": [], "next_before_ordinal": None}

    class Client:
        def request(self, method, params):
            calls.append((method, params))
            return expected

    monkeypatch.setattr(execution_client, "service", lambda: SimpleNamespace(client=Client()))
    result = execution_client.read_agent_chat("read_chat_message_page",
        "resident_test", before_ordinal=4, limit=2,
    )
    assert result == expected
    assert calls == [("agent_data.chat_read", {
        "method": "read_chat_message_page", "args": ["resident_test"],
        "kwargs": {"before_ordinal": 4, "limit": 2},
    })]


def test_history_page_over_the_execution_socket(isolated_portal_case, tmp_path, monkeypatch):
    from tests.support.execution_layer_test_support import _stack, _close

    _, server, thread, _, service = _stack(tmp_path)
    monkeypatch.setattr(execution_client, "service", lambda: service)
    try:
        args = {"limit": 1}
        expected = server.agent_data.read_chat_message_page("resident_000000000001", **args)
        assert execution_client.read_agent_chat("read_chat_message_page", "resident_000000000001", **args) == expected
        rid = "resident_000000000001"
        message = server.agent_data.display_chat_message(rid, {
            "message_id":"location", "role":"user", "author_id":"alice",
            "content_parts":[{"type":"text","text":"body"}],
        })
        assert execution_client.input_source_segment_id(rid, "location") == message["segment_id"]
        assert execution_client.agent_data.chat_message_position(rid, "location") == {
            "ordinal":1, "segment_id":message["segment_id"]}
        def search():
            return execution_client.read_agent_chat("search_chat_messages", [rid], "body", offset=0, limit=1)
        result = search()
        assert result["results"][0]["message"]["segment_id"] == message["segment_id"]
        assert not result["has_more"]
        server.agent_data.clear_chat(rid, actor_ref="alice")
        assert search() == {"results": [], "has_more": False}
        assert execution_client.agent_data.chat_message_position(rid, "location") is None
    finally:
        _close(server, thread)


def test_context_reads_preserve_absent_and_typed_results_over_the_socket(isolated_portal_case, tmp_path, monkeypatch):
    from tests.support.execution_layer_test_support import _stack, _close

    _, server, thread, _, service = _stack(tmp_path)
    monkeypatch.setattr(execution_client, "service", lambda: service)
    agent = "resident_000000000001"
    queries = [
        ("agent_context_snapshot", [agent], {"references_only": True}),
        ("delivery_context_snapshot", [agent], {"message_id": ""}),
        ("context_evidence_snapshot", [agent], {}),
        ("latest_provider_session_ref", [agent], {}),
        ("latest_context_compaction", [agent], {}),
        ("message_in_context", [agent, "missing"], {}),
        ("provider_user_prompts", [], {"provider": "codex", "backend_session_id": "missing"}),
        ("message_provider_prompts", [agent, "missing"], {}),
    ]
    try:
        server.agent_data.ensure_agent(agent)
        for method, args, kwargs in queries:
            expected = getattr(server.agent_data, method)(*args, **kwargs)
            actual = getattr(execution_client, method)(*args, **kwargs)
            assert type(actual) is type(expected)
            if method == "context_evidence_snapshot":
                for sample in (actual, expected):
                    assert sample["trace_positions"].pop("sampled_at")
            assert actual == expected
        with pytest.raises(ValueError, match="Context input boundary"):
            execution_client.delivery_context_snapshot(agent, message_id="missing")
        with pytest.raises(ValueError, match="Unsupported"):
            service.client.request("agent_data.context_read", {"method": "reset_context"})
    finally:
        _close(server, thread)

def test_delivery_context_tracks_mailbox_input_before_and_after_placement(resident_record):
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service.resident import conversation_stream

    rid = resident_record["resident_id"]
    repo = conversation_stream.get_repository()
    store = get_agent_data_store()
    prior = store.put_segment(segment_type="model", content="previous reply")
    store.append_agent_segments(rid, [prior], actor_ref="test")
    message = {"message_id": "waiting", "role": "user", "author_id": "alice",
               "created_at": "2026-12-08T07:56:13Z", "content_parts": [{"type": "text", "text": "next"}]}
    repo.accept_user_message(rid, message)
    def history():
        return [s["segment_id"] for s in execution_client.delivery_context_snapshot(
            rid, message_id="waiting")["segments"]]
    assert history() == [prior]
    assert repo.waiting(rid, "waiting")
    repo.commit_user_message(rid, message)
    later = store.put_segment(segment_type="model", content="later reply")
    store.append_agent_segments(rid, [later], actor_ref="test")
    assert history() == [prior]
    # The input may have been placed after Society sampled the mailbox.
    snapshot = store.delivery_context_snapshot(rid, message_id="waiting", mailbox_pending=True)
    assert [s["segment_id"] for s in snapshot["segments"]] == [prior]


def test_society_append_group_rolls_back_and_replays_over_socket(resident_record, monkeypatch):
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service.resident import conversation_stream

    rid = resident_record["resident_id"]
    repo = conversation_stream.get_repository()
    store = get_agent_data_store()
    at = "2026-11-30T00:00:00Z"
    member = {"message_id": "member", "role": "user", "author_id": "alice", "created_at": at,
              "content_parts": [{"type": "text", "text": "hello"}]}
    group = {**member, "message_id": "group", "content_parts": [
        {"type": "mailbox", "members": [{"message_id": "member"}]},
    ]}
    repo.accept_user_message(rid, member)

    def failed_merge(*args):
        raise ValueError("group placement failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "merge_message_group", failed_merge)
        with pytest.raises(ValueError, match="group placement failed"):
            repo.append_message(rid, group)
    assert store.displayed_chat_message_ids(rid) == []
    assert repo.state_store.mailbox_entry(rid, "member")
    repo.append_message(rid, group)
    repo.append_message(rid, group)
    assert store.displayed_chat_message_ids(rid) == ["group"]
    assert not repo.state_store.mailbox_entry(rid, "member")
    assert repo.messages.stored_messages_many([(rid, "member")])[(rid, "member")]["message_id"] == "member"
    parts = [*group["content_parts"], {"type": "text", "text": "reviewed"}]
    repo.update_message(rid, "group", message={**group, "content_parts": parts})
    assert repo.message(rid, "group")["content_parts"] == parts


def test_society_resource_change_receipt_and_context_archive_over_socket(resident_record, monkeypatch):
    from management_portal.society_service.resident import conversation_stream, lifecycle_steps_domain, resource_changes

    repo = conversation_stream.get_repository()
    rid = resident_record["resident_id"]
    execution = "execution-0123456789abcdef01234567"
    at = "2026-12-01T00:00:00Z"
    before = {"version": "1", "text": "old", "sha256": "old"}
    change = {"execution_id": execution, "actor": rid, "change_id": "change", "resource_id": "resource",
              "address": "resource/file/sample", "path": "sample", "created_at": at,
              "before": before, "after": {"version": "2", "text": "new", "sha256": "new"}}
    calls = []
    def changes(execution_id, *, actor):
        calls.append((execution_id, actor))
        return [change]
    monkeypatch.setattr(resource_changes, "get_resource_service", lambda: SimpleNamespace(execution_content_changes=changes))
    output = resource_changes.display_outputs(repo, rid, execution)
    assert output[0]["content_parts"][0]["changes"][0]["after_version"] == "2"
    assert resource_changes.display_outputs(repo, rid, execution) == output
    assert calls == [(execution, rid)]
    repo.append_message(rid, {"message_id": "m", "role": "user", "author_id": "alice", "created_at": at,
                              "content_parts": [{"type": "text", "text": "archived"}]})
    step = {"kind": "context_archive", "resident_id": rid, "trace_position": repo.agent_data.trace_length(rid),
            "message_ids": ["m"], "reset_at": at, "archived_at": at}
    lifecycle_steps_domain.apply_resident_lifecycle_step("clear", step)
    repo.append_message(rid, {"message_id": "next", "role": "user", "author_id": "alice", "created_at": at,
                              "content_parts": [{"type": "text", "text": "after"}]})
    lifecycle_steps_domain.apply_resident_lifecycle_step("clear", step)
    assert repo.context_reset_boundary(rid) == ["next"]
