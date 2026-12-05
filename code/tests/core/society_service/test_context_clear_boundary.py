"""Clearing a Resident's context leaves nothing of it for a restart or a Fork.

The Provider sessions that ran before the clear hold the cleared context.
A restart must not hand their compaction summary to the new session, a Fork
that has not run yet loses the context it inherited, a cleared Resident forks
with an empty context, and a native session that is still running a turn is
not released (its daemon would carry it on into the next turn).

:module: resident.fork-handoff
:importance: P1
"""
from __future__ import annotations
from tests.support.agent_data_test_support import sequence_members

from types import SimpleNamespace
from unittest import mock

import pytest

from management_portal.execution.providers.claude import backend as claude_backend
from management_portal.execution.agent_data.data_store import AgentDataStore, get_agent_data_store
from management_portal.execution.agent_data.data_session_capture import persist_provider_compaction
from management_portal.society_service.resident import domain as resident_domain, execution_work as resident_execution_work, fork_domain as resident_fork_domain, lifecycle_steps_domain as resident_lifecycle_steps_domain, record_domain as resident_record_domain, restart_domain as resident_restart_domain, session_backend_domain as resident_session_backend_domain
from management_portal.society_service import project_folders
from tests.support.resident_creation_test_support import future_creation_store, _append_conversation_turn, _new_session_payload


def _session_with_execution(store: AgentDataStore, agent_id: str, *, started_at: str) -> str:
    session = store.ensure_provider_session(
        provider="codex", backend_route_id="zero",
        backend_session_id=f"thread-{agent_id}", agent_id=agent_id, actor_ref="sample_admin",
    )
    execution_id = f"execution-{agent_id}"
    store.begin_execution(
        execution_id=execution_id, agent_id=agent_id,
        actor_ref="sample_admin", provider="codex", started_at=started_at,
    )
    store.bind_execution_provider_session(execution_id, provider_session_ref=session["provider_session_ref"])
    return str(session["provider_session_ref"])


def test_sessions_from_before_a_clear_are_not_the_newest_context() -> None:
    """清空之前的会话不再作为最新上下文"""
    store = AgentDataStore()
    agent_id = "resident_clear_boundary_store"
    ref = _session_with_execution(store, agent_id, started_at="2026-10-05T09:13:18.194Z")
    persist_provider_compaction(
        store, provider_session_ref=ref, agent_id=agent_id,
        operation_id=f"execution-{agent_id}", actor_ref="sample_admin", provider="codex",
        content={"replacement_history": [{"type": "message", "role": "user",
                                          "content": [{"type": "input_text", "text": "CODEX-WALRUS-93"}]}]},
        created_at="2026-10-05T09:13:30Z",
    )

    assert store.latest_provider_session_ref(agent_id) == ref
    assert store.latest_context_compaction(agent_id) is not None
    # Cleared at 09:13:38: the session ran before, so it holds cleared context.
    assert store.latest_provider_session_ref(agent_id, since="2026-10-05T09:13:38.000Z") == ""
    assert store.latest_context_compaction(agent_id, since="2026-10-05T09:13:38Z") is None
    # A clear before the session started does not hide it; precision may differ.
    assert store.latest_provider_session_ref(agent_id, since="2026-10-05T09:13:18Z") == ref


def test_a_restart_after_a_clear_hands_over_no_compaction_summary(monkeypatch):
    from tests.support.resident_account_switch_protocol_test_support import _fresh_bound_domain, _effective_history
    from management_portal.society_service.resident import execution_domain as resident_execution_domain
    record, _, saved, store, _ = _fresh_bound_domain(monkeypatch)
    _effective_history(record['resident_id'])
    reset_at = '2099-01-01T00:00:00Z'
    store.reset_provider_context(record['resident_id'], reset_at=reset_at, actor_ref='alice')
    record['context_reset_at'] = reset_at
    resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {'target_account': 'one'})
    monkeypatch.setattr(resident_execution_domain, '_prepare_resident_prompt', lambda r, j: {**j, 'actual_sent_prompt': j['raw_message']})
    prepared = resident_execution_domain._portable_context_execution(saved[-1], {'raw_message': 'continue'})
    assert 'fork_context_input' not in prepared


def test_clear_context_resets_persisted_heat_and_lineage_badge(future_creation_store, monkeypatch):
    """清空后无新任务时，热度和图徽章不得沿用旧上下文用量。"""
    from management_portal.society_service.resident import directory_domain as resident_directory_domain; from management_portal.society_service.lineage import reads as lineage_reads

    source = resident_domain.register_resident(_new_session_payload("Clear heat"), "sample_admin")
    resident_id = source["resident_id"]
    record = resident_record_domain.find_resident(resident_id)
    record.update(last_token_usage={"input_tokens": 170_700},
                  last_token_usage_at="2026-01-01T00:00:00Z",
                  last_turn_usage={"input_tokens": 170_700},
                  last_turn_usage_at="2026-01-01T00:00:00Z",
                  last_model_context_window=200_000)
    resident_record_domain.save_resident_record(record)
    assert resident_directory_domain.get_resident_context_pressures([resident_id], "sample_admin")[resident_id]["heat_level"] == "hot"
    lineage_reads.get_node_message_counts(source["lineage_id"], "sample_admin")
    _clear(resident_id, monkeypatch, expected_releases=0)
    cleared = resident_record_domain.find_resident(resident_id)
    assert not cleared.get("last_token_usage")
    assert not cleared.get("last_token_usage_at")
    pressure = resident_directory_domain.get_resident_context_pressures([resident_id], "sample_admin")[resident_id]
    assert pressure["context_tokens"] == 0 and pressure["heat_level"] == "normal"
    nodes = lineage_reads.get_node_message_counts(source["lineage_id"], "sample_admin")["sessions"]
    node = next(item for item in nodes if item["resident_id"] == resident_id)
    assert node["context_pressure"]["context_tokens"] == 0
    assert node["context_pressure"]["heat_level"] == "normal"


@pytest.mark.parametrize("observed_at,expected", [
    ("2026-01-01T00:00:00Z", 0), ("", 0),
    ("2026-01-02T00:00:00.000Z", 170_700),
    ("2026-01-03T00:00:00Z", 170_700),
])
def test_context_heat_observations_respect_clear_boundary(observed_at, expected):
    """已清空节点的历史用量不需再清空一次；新轮观测照常显示。"""
    from management_portal.society_service.resident import directory_domain as resident_directory_domain

    pressure = resident_directory_domain._resident_scope_context_pressure({
        "context_reset_at": "2026-01-02T00:00:00Z",
        "last_token_usage": {"input_tokens": 170_700},
        "last_token_usage_at": observed_at,
    })
    assert pressure["context_tokens"] == expected
    assert pressure["heat_level"] == ("normal" if not expected else "warm")


def test_a_restart_right_after_a_clear_only_configures(monkeypatch) -> None:
    """清空后立即重启只应用配置"""
    from tests.support.session_restart_test_support import _restart_domain
    from management_portal.society_service.resident import backend as resident_backend

    record, operations, _saved = _restart_domain(monkeypatch)
    record["backend_route_id"] = "one"
    record["context_reset_at"] = "2026-10-05T09:13:38.000Z"
    monkeypatch.setattr(resident_backend, "session_record", lambda *_a, **_kw: {})
    # The newest Provider session ran before the clear.
    monkeypatch.setattr(resident_restart_domain.execution_port, "latest_provider_session_ref",
                        lambda _resident_id, since="": "" if since else "provider_session_cleared", raising=False)

    result = resident_domain.restart_resident_session(record["resident_id"], "alice", {})

    assert result["configuration_only"] is True
    assert operations == []


def _clear(resident_id: str, monkeypatch, *, expected_releases: int = 1) -> dict:
    released = []
    monkeypatch.setattr(resident_session_backend_domain, "run_backend_session_operation",
                        lambda **kwargs: released.append(kwargs) or {})
    monkeypatch.setattr('management_portal.society_service.resident.execution_domain.resume_resident_execution',
                        lambda _resident_id: None)
    result = resident_domain.reset_resident_context(resident_id, "sample_admin")
    assert resident_lifecycle_steps_domain.resume_resident_lifecycle_operation(result["operation_id"])
    assert [call["operation"] for call in released] == ["release"] * expected_releases
    return resident_record_domain.find_resident(resident_id)


@pytest.mark.parametrize("cancel", [False, True])
def test_waiting_clear_preserves_next_input_and_reuses_receipt(future_creation_store, monkeypatch, cancel):
    """Wait clears at a durable boundary; a cancelled wait never archives anything."""
    from management_portal.society_service.resident import deferred_restart as resident_deferred_restart, execution_work as resident_execution_work

    record = resident_domain.register_resident(_new_session_payload("Waiting clear"), "sample_admin")
    rid = record["resident_id"]
    _append_conversation_turn(rid, 0)
    job = {"execution_id": "execution-running", "user_message_id": "msg_original",
           "submitted_at": "2026-11-26T00:00:00Z"}
    monkeypatch.setattr(resident_execution_work, "read", lambda _: job)
    monkeypatch.setattr(resident_execution_work, "clear", lambda *_: pytest.fail("the queued input must survive"))
    monkeypatch.setattr('management_portal.society_service.resident.restart_handoff.advance', lambda _: False)
    monkeypatch.setattr('management_portal.society_service.resident.execution_domain.resume_resident_execution', lambda _: None)
    args = {"active_execution_policy": "wait", "idempotency_key": "wait-clear-test"}
    receipt = resident_domain.reset_resident_context(rid, "sample_admin", **args)
    assert receipt["phase"] == "waiting_current_execution"
    assert resident_domain.reset_resident_context(rid, "sample_admin", **args) == receipt
    waiting = resident_record_domain.find_resident(rid)
    assert not waiting.get("context_reset_at")
    assert waiting["intake_open"] is False
    resident_deferred_restart.advance(waiting)
    assert not resident_record_domain.find_resident(rid).get("context_reset_at")
    job.clear()
    job.update(execution_id="execution-next", user_message_id="msg_next",
               queue=[{"message_id": "msg_later"}])
    next_input = dict(job)
    assert resident_deferred_restart.blocks_new_execution(waiting, job)
    if cancel:
        from management_portal import permission_system
        allows = permission_system.allows
        with monkeypatch.context() as restricted:
            restricted.setattr(permission_system, "allows",
                               lambda actor, name, args: name != "ClearContext" and allows(actor, name, args))
            with pytest.raises(PermissionError, match="ClearContext"):
                resident_domain.cancel_resident_session_restart(rid, "sample_admin", receipt["restart_id"])
        resident_domain.cancel_resident_session_restart(rid, "sample_admin", receipt["restart_id"])
    else:
        # Reconcile from durable state after the previous execution has settled.
        resident_deferred_restart.run("test", {"resident_id": waiting["resident_id"],
                                             "request_id": waiting["session_restart"]["deferred"]["request_id"]})
    after = resident_record_domain.find_resident(rid)
    assert after["intake_open"] is True
    assert after.get("backend_route_id") == record.get("backend_route_id")
    assert after["session_restart"]["restart_id"] == receipt["restart_id"]
    assert after["session_restart"]["status"] == ("cancelled" if cancel else "completed")
    assert bool(after.get("context_reset_at")) is (not cancel)
    assert job == next_input
    assert resident_deferred_restart.blocks_new_execution(after, job) is (not cancel)
    if not cancel:
        from management_portal.society_service.resident import execution_engine_domain as resident_execution_engine_domain, restart_handoff as resident_restart_handoff
        with pytest.raises(resident_restart_handoff.ExecutionHandedOff):
            resident_execution_engine_domain.bind_or_resume_resident_execution(None, None, waiting, job)
        monkeypatch.setattr(resident_session_backend_domain, "run_backend_session_operation", lambda **_: {})
        cleanup = after["session_restart"]["cleanup_operation_id"]
        assert resident_lifecycle_steps_domain.resume_resident_lifecycle_operation(cleanup)
        assert not resident_deferred_restart.blocks_new_execution(after, job)
        assert not get_agent_data_store().read_chat_messages(rid)
        assert job == next_input
        with pytest.raises(resident_restart_handoff.ExecutionHandedOff):
            resident_execution_engine_domain.bind_or_resume_resident_execution(None, None, waiting, job)


def test_a_cleared_resident_forks_with_an_empty_context(future_creation_store, monkeypatch) -> None:  # noqa: F811
    """已清空的 Resident Fork 出的上下文为空"""
    source = resident_domain.register_resident(_new_session_payload("Clear fork fixture"), "sample_admin")
    _append_conversation_turn(source["resident_id"], 0)
    before = resident_record_domain.find_resident(source["resident_id"])
    assert resident_fork_domain._fork_provider_context_snapshot(before)["segments"]

    cleared = _clear(source["resident_id"], monkeypatch)

    assert cleared["context_reset_at"]
    snapshot = resident_fork_domain._fork_provider_context_snapshot(cleared)
    assert snapshot is not None and snapshot["empty_context"] is True
    assert snapshot["segments"] == []
    assert get_agent_data_store().latest_provider_session_ref(source["resident_id"])  # history is kept


def test_a_fork_cleared_before_its_first_turn_loses_the_inherited_context(
    future_creation_store, monkeypatch,  # noqa: F811
) -> None:
    """Fork 在首轮前被清空时丢弃继承的上下文"""
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: future_creation_store)
    source = resident_domain.register_resident(_new_session_payload("Seed source"), "sample_admin")
    _append_conversation_turn(source["resident_id"], 0)
    child_id = resident_domain.create_resident_context_fork(
        source["resident_id"], "sample_admin", 5,
    )["resident_id"]
    store = get_agent_data_store()
    inherited_ids = [segment["segment_id"] for segment in store.agent_context_snapshot(child_id)["segments"]]
    assert inherited_ids

    # The Fork's creation job has ended; its first turn has not started.
    monkeypatch.setattr(resident_execution_work, "is_active", lambda _job: False)
    cleared = _clear(child_id, monkeypatch, expected_releases=0)

    assert cleared["context_reset_at"]
    assert store.agent_context_snapshot(child_id)["segments"] == []
    assert set(inherited_ids) <= set(store.sequence_segment_ids(store.trace_sequence_id(child_id)))


class _Daemon:
    def __init__(self, closed: dict) -> None:
        self.result, self.calls = closed, []

    def close_session(self, session_key: str, session_id: str = "") -> dict:
        self.calls.append((session_key, session_id))
        return self.result


def _release(backend_class, daemon: _Daemon):
    backend = backend_class()
    backend.client_factory = lambda: daemon  # type: ignore[method-assign]
    invocation = mock.Mock()
    invocation.request.operation = "release"
    invocation.request.input_media = ()
    invocation.request.runtime_options = {"session_key": "resident:resident_x", "provider_profile": "claude_one"}
    invocation.session.backend_route_id = "claude_one"
    invocation.session.backend_session_id = "claude-session-old"
    return backend.execute(invocation, mock.Mock())


@pytest.mark.parametrize("closed", [
    {"closed": True},
    {"closed": False, "reason": "session not loaded"},
])
def test_a_native_release_closes_an_idle_or_unloaded_session(closed) -> None:
    """原生释放关闭空闲或未加载的会话"""
    daemon = _Daemon(closed)
    result = _release(claude_backend.ClaudeBackend, daemon)
    assert daemon.calls == [("resident:resident_x", "claude-session-old")]
    assert result.output["operation"] == "release"


def test_a_native_release_waits_for_the_running_turn() -> None:
    """原生释放等待正在运行的一轮结束"""
    daemon = _Daemon({"closed": False, "reason": "session has an active turn", "session_id": "claude-session-old"})
    with pytest.raises(RuntimeError, match="active turn"):
        _release(claude_backend.ClaudeBackend, daemon)


def _trace(store: AgentDataStore, agent_id: str) -> list[tuple[str, str]]:
    return [(item["segment_id"], item["segment_type"]) for item in sequence_members(store, store.trace_sequence_id(agent_id))]


def _recorded(store: AgentDataStore, agent_id: str, segment_id: str, created_at: str, kind: str = "input") -> None:
    store.put_segment(segment_id=segment_id, segment_type=kind, content=segment_id,
                      started_at=created_at, created_by_agent_id=agent_id)
    store.append_agent_segments(agent_id, [segment_id], actor_ref='sample_admin')


def _operation_positions(store, agent):
    with store.database.read() as connection:
        return {row["operation_id"]: int(row["ordinal"]) for row in connection.execute(
            "SELECT operation_id,ordinal FROM positioned_operations WHERE sequence_id=%s",
            (store.trace_sequence_id(agent),)).fetchall()}


def test_clearing_a_resident_marks_its_trace(future_creation_store, monkeypatch) -> None:  # noqa: F811
    """ClearContext 在清空时的 trace 末尾写入清空标记

    清空记下当时 trace 的长度，生命周期步骤把 context_reset 段放在那里：之前的 trace 不变，清空后、写标记前送达的消息排在标记之后；标记记下 Resident 记录上的 context_reset_at、清空者和被归档的消息。

    :module: execution.persistence
    """
    source = resident_domain.register_resident(_new_session_payload("Clear mark fixture"), "sample_admin")
    resident_id = source["resident_id"]
    _append_conversation_turn(resident_id, 0)
    store = get_agent_data_store()
    before = _trace(store, resident_id)
    shown = store.displayed_chat_message_ids(resident_id)
    released = []
    monkeypatch.setattr(resident_session_backend_domain, "run_backend_session_operation",
                        lambda **kwargs: released.append(kwargs) or {})
    monkeypatch.setattr('management_portal.society_service.resident.execution_domain.resume_resident_execution',
                        lambda _resident_id: None)

    result = resident_domain.reset_resident_context(resident_id, "sample_admin")
    # A message sent right after the clear is recorded before the mark is written.
    _recorded(store, resident_id, "segment_clear_mark_next_request", "2026-01-01T00:00:00Z")
    assert resident_lifecycle_steps_domain.resume_resident_lifecycle_operation(result["operation_id"])
    cleared = resident_record_domain.find_resident(resident_id)

    after = _trace(store, resident_id)
    assert after[:len(before)] == before and len(after) == len(before) + 1
    assert after[-1] == ("segment_clear_mark_next_request", "input")
    assert store.read_chat_messages(resident_id) == []
    positions = _operation_positions(store, resident_id)
    assert len(positions) == 1
    with store.database.read() as connection:
        operation = connection.execute("SELECT kind,created_at,data_json FROM agent_operations WHERE operation_id=%s", (next(iter(positions)),)).fetchone()
    assert operation["kind"] == "context_reset"
    from management_common.database.time import instant
    assert operation["created_at"] == instant(cleared["context_reset_at"])
    assert shown


def test_clear_receipt_survives_failure_reading_queue_after_commit(future_creation_store, monkeypatch):
    from management_portal.society_service.resident import input_queue_domain
    from tests.support.isa_test_support import run

    record = resident_domain.register_resident(_new_session_payload("Lost clear response"), "sample_admin")
    args = {"resident_id": record["resident_id"]}
    with monkeypatch.context() as patch:
        def unavailable(*args, **kw):
            raise RuntimeError("queue projection unavailable")
        patch.setattr(input_queue_domain, "resident_operation_result", unavailable)
        first = run("ClearContext", args, key="clear-with-lost-response")
    assert first.error["commit_state"] == "unknown", first.error
    repeated = run("ClearContext", args, key="clear-with-lost-response")
    assert repeated.instruction_id == first.instruction_id and repeated.replayed
    assert repeated.result["reset"] and repeated.result["operation_id"]
