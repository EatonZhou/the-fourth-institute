"""Completion of a Resident's turn: wake-ups, applied completions, final messages, failures and the
projection intents of job writes.

:module: resident.identity
:importance: P2
"""
from __future__ import annotations
from tests.support.resident_delivery_test_support import published_delivery as _published_delivery
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.domain_ports import execution_port
from management_portal.execution import slash_commands

from types import SimpleNamespace
from unittest import mock

import pytest

pytestmark = pytest.mark.usefixtures("registered_execution_defaults")

from management_portal.society_service.resident import execution_domain as resident_execution_domain, intake_domain as resident_intake_domain, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, record_domain as resident_record_domain, session_backend_domain as resident_session_backend_domain, domain_common as resident_domain_common, input_queue_domain as resident_input_queue_domain, execution_engine_domain as resident_execution_engine_domain
from management_portal.society_service.resident import finalization_retry
from management_portal.society_service import lifecycle
from management_portal.society_service.resident import domain as backend
from management_portal.society_service.resident.execution_work import bind_execution
from tests.support.resident_execution_test_support import _message_text, _deliver_session
from tests.support.resident_execution_test_support import resident_record  # noqa: F401 - fixture


def test_running_job_projection_does_not_run_recovery(
    resident_record: dict[str, object],
) -> None:
    """读取运行中任务投影不启动恢复"""
    resident_execution_work.write(resident_record, {

        "execution_id": "execution-projection-read",
        "actor": "CASE-A",
        "queue": [],
     "submitted_at": "2026-10-14T00:00:00Z"})

    with mock.patch.object(
        resident_execution_domain,
        "_prepare_resident_continuation",
        side_effect=AssertionError("read projection invoked recovery"),
    ):
        projected = resident_input_queue_domain.active_resident_execution(resident_record)

    assert projected['execution_id'] == 'execution-projection-read'


def test_reopened_job_failure_appends_a_new_terminal_event(
    resident_record: dict[str, object],
) -> None:
    """任务重新执行失败时追加独立终态消息"""
    resident_id = str(resident_record["resident_id"])
    job = {

        "execution_id": "execution-first",
        "finished_at": "2026-08-25T01:00:00Z",
     "submitted_at": "2026-10-14T00:00:00Z"}
    resident_input_queue_domain.persist_failed_execution_message(
        resident_id,
        job,
        "first failure",
        {"message": "first failure"},
    )
    first_message_id = str(job["failure_message_id"])

    job.pop("failure_message_id")
    job.pop("failure_message_persisted_at")
    job["execution_id"] = "execution-second"
    job["finished_at"] = "2026-08-25T02:00:00Z"
    resident_input_queue_domain.persist_failed_execution_message(
        resident_id,
        job,
        "second failure",
        {"message": "second failure"},
    )

    assert job["failure_message_id"] != first_message_id
    assert resident_conversation_stream.get_repository().message(
        resident_id,
        str(job["failure_message_id"]),
    )["content_parts"][0]["text"] == "second failure"


def test_promoted_failures_each_persist_their_own_notice(resident_record):
    """队列逐项提升失败时分别保存通知并清除前轮状态

    :module: resident.conversation"""
    resident_id = str(resident_record["resident_id"])
    job = { "execution_id": "execution-first",
           "finished_at": "2026-10-11T00:00:00Z", "runtime_error": {"message": "first"},
           "execution_event_cursor": 23, "submitted_at": "2026-10-14T00:00:00Z"}
    resident_input_queue_domain.persist_failed_execution_message(resident_id, job, "first", {"message": "first"})
    first_id = job["failure_message_id"]
    resident_execution_work.promote_queue_item(job, {'execution_id': "job_second", "user_message_id": "second"}, [], "now")
    assert not set(job) & {"failure_message_id", "failure_message_persisted_at", "runtime_error", "execution_event_cursor"}
    resident_input_queue_domain.persist_failed_execution_message(resident_id, job, "second", {"message": "second"})
    assert job["failure_message_id"] != first_id
    repository = resident_conversation_stream.get_repository()
    assert repository.message(resident_id, first_id)["content_parts"][0]["text"] == "first"
    assert repository.message(resident_id, job["failure_message_id"])["content_parts"][0]["text"] == "second"


def test_runnable_local_jobs_wake_the_lineage_coordinator(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可运行的本地任务唤醒 Lineage 协调者"""
    notifications: list[str] = []
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda resident_id: notifications.append(str(resident_id)),
    )
    resident_execution_work.write(
        resident_record,
        {
            'execution_id': "main_local_wake",
            'operation': "main_bootstrap",
            "actor": "CASE-A",
            "status": "queued",
            "queue_reason": "starting",
        },
    )
    assert notifications == [
        str(resident_record["resident_id"]),
    ]
    execution_work = resident_execution_work.read(resident_record)
    assert execution_work["execution_id"] == "main_local_wake"
    assert resident_execution_work.execution_id(execution_work)
    assert resident_execution_work.continuation_needed(resident_record, execution_work)


def test_execution_bound_job_wakes_completion_continuation(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已绑定执行的任务唤醒完成续接"""
    notifications: list[str] = []
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda resident_id: notifications.append(str(resident_id)),
    )

    resident_execution_work.write(
        resident_record,
        {

            "actor": "CASE-A",
            "execution_id": "execution-" + "8" * 24,
            "queue": [],
         "submitted_at": "2026-10-14T00:00:00Z"},
    )
    assert notifications == [str(resident_record["resident_id"])]


def test_applied_completion_retries_ack_without_reapplying_completion(
    resident_record: dict[str, object],
) -> None:
    """完成结果已应用时仅重试确认且不重复应用"""
    job = {
        'execution_id': "execution-" + "6" * 24,
        "actor": "CASE-A",
        "queue": [],
        **resident_execution_work.continuation_fields(resident_record),
    }
    bind_execution(
        job,
        execution_id="execution-" + "6" * 24,


        now="2026-08-17T00:00:00Z",
    )
    resident_execution_domain._mark_completion_applied(job, "2026-08-17T00:01:00Z")
    continuation_id = str(job["continuation_id"])
    resident_execution_work.write(resident_record, job)

    with mock.patch.object(
        resident_input_queue_domain,
        "acknowledge_execution",
        side_effect=[False, True],
    ):
        assert resident_execution_domain._finalize_applied_execution(
            str(resident_record["resident_id"]),
            continuation_id,
            job,
        ) is False
        assert resident_execution_work.completion_applied(
            resident_execution_work.read(resident_record)
        )
        assert resident_execution_domain._finalize_applied_execution(
            str(resident_record["resident_id"]),
            continuation_id,
            job,
        ) is False

    assert resident_execution_work.read(resident_record) == {}


def test_a_second_finalizer_of_one_completion_keeps_the_promoted_queue_item(
    resident_record: dict[str, object],
) -> None:
    """同一完成结果被二次收尾时保留已提升的队列输入

    :module: resident.conversation
    :aspects: functional, performance
    """
    # Two runners can finalize the same applied completion (the runner and a recovery).
    # Promotion keeps the continuation, so only the job ID shows the queue already advanced.
    resident_id = str(resident_record["resident_id"])
    completed = {
        'execution_id': "execution-" + "7" * 24,
        "actor": "test-actor",
        "user_message_id": "message_first_batch",
        "queue": [{'execution_id': "job_second_batch", "user_message_id": "message_second_batch",
                   "message": "second batch", "actor": "test-actor",
                   "input_message": {"message_id": "message_second_batch", "role": "user", "author_id": "test-actor",
                                     "content_parts": [{"type": "text", "text": "second batch"}]}}],
        **resident_execution_work.continuation_fields(resident_record),
    }
    bind_execution(completed, execution_id="execution-" + "7" * 24,
                    now="2026-09-29T08:25:35Z")
    resident_execution_domain._mark_completion_applied(completed, "2026-09-29T08:26:01Z")
    continuation_id = str(completed["continuation_id"])
    resident_execution_work.write(resident_record, completed)

    with mock.patch.object(resident_input_queue_domain, "acknowledge_execution", return_value=True), \
            mock.patch.object(resident_input_queue_domain, "reconcile_queued_turn_inputs", return_value=True):
        assert resident_execution_domain._finalize_applied_execution(resident_id, continuation_id, completed) is True
        assert resident_execution_domain._finalize_applied_execution(resident_id, continuation_id, completed) is False

    current = resident_execution_work.read(resident_record)
    assert current['execution_id'].startswith('execution-')
    assert current["user_message_id"] == "message_second_batch"


def test_resident_success_uses_shared_applied_completion_finalizer(
    resident_record: dict[str, object],
) -> None:
    """Resident 成功执行通过共享收尾器处理已应用结果"""
    resident_id = str(resident_record["resident_id"])
    resident_conversation_stream.get_repository().append_message(
        resident_id,
        {
            "message_id": "message_main_next",
            "role": "user",
            "content_parts": [{"type": "text", "text": "continue"}],
            "created_at": "2026-08-17T00:00:00Z",
            "author_id": "CASE-A",
        },
    )
    job = {
        'execution_id': "execution-" + "9" * 24,
        "actor": "CASE-A",
        "queue": [{
            'execution_id': "job_main_next",
            "user_message_id": "message_main_next",
            "message": "continue",
            "raw_message": "continue",
            "actor": "CASE-A",
        }],
        **resident_execution_work.continuation_fields(resident_record),
    }
    bind_execution(
        job,
        execution_id="execution-" + "9" * 24,


        now="2026-08-17T00:00:00Z",
    )
    continuation_id = str(job["continuation_id"])
    resident_execution_work.write(resident_record, job)
    updated_record = dict(resident_record)
    updated_record["session_state"] = "active"

    with (
        mock.patch.object(
            resident_execution_domain,
            "send_to_resident_backend",
            return_value=(
                {
                    'execution_id': job['execution_id'],
                    "created_at": "2026-08-17T00:01:00Z",
                },
                updated_record,
            ),
        ) as send,
        mock.patch.object(
            resident_execution_domain,
            "_finalize_applied_execution",
            return_value=False,
        ) as finalize,
        mock.patch.object(resident_execution_domain, "_notify_lineage_message_completed") as notify,
    ):
        resident_execution_domain.run_resident_execution(resident_id, continuation_id)

    send.assert_called_once()
    finalize.assert_called_once()
    persisted = resident_execution_work.read(resident_record)
    assert resident_execution_work.completion_applied(persisted)
    assert finalize.call_args.args[:2] == (resident_id, continuation_id)
    assert notify.call_args.kwargs["completed_at"] == persisted["completion_applied_at"]
    assert notify.call_args.kwargs["completed_at"] != "2026-08-17T00:01:00Z"


@pytest.mark.parametrize("failed_saves", [1, 2])
def test_completed_input_survives_resident_finalization_lock_timeout(resident_record, monkeypatch, failed_saves):
    """业务输入已完成后，Resident收尾写入超时不能发布失败或丢失完成事件。"""
    from psycopg.errors import LockNotAvailable

    resident_id = str(resident_record["resident_id"])
    message_id = "msg_" + "a" * 32
    repository = resident_conversation_stream.get_repository()
    repository.append_message(resident_id, {
        "message_id": message_id, "role": "user", "author_id": "CASE-A",
        "content_parts": [{"type": "text", "text": "Complete once"}],
        "created_at": "2026-08-17T00:00:00Z",
    })
    job = {"execution_id": "execution-" + "8" * 24, "actor": "CASE-A",
           "user_message_id": message_id, "queue": [],
           "lineage_id": resident_record["lineage_id"],
           **resident_execution_work.continuation_fields(resident_record)}
    bind_execution(job, execution_id=job["execution_id"], now="2026-08-17T00:00:00Z")
    resident_execution_work.write(resident_record, job)
    delivered = []
    facts = []
    save = resident_record_domain.save_resident_record
    failures = []

    def deliver(record, current_job):
        delivered.append(current_job["execution_id"])
        repository.set_input_state(resident_id, message_id, "completed",
                                   updated_at="2026-08-17T00:01:00Z")
        return {"created_at": "2026-08-17T00:01:00Z"}, {**record, "session_state": "active"}

    def save_after_delivery(record, **options):
        if delivered and len(failures) < failed_saves:
            failures.append("lock_timeout")
            raise LockNotAvailable("canceling statement due to lock timeout")
        return save(record, **options)

    monkeypatch.setattr(resident_execution_domain, "send_to_resident_backend", deliver)
    monkeypatch.setattr(resident_input_queue_domain, "acknowledge_execution", lambda job: True)
    monkeypatch.setattr(resident_record_domain, "save_resident_record", save_after_delivery)
    monkeypatch.setattr(resident_execution_domain, "_notify_lineage_message_completed",
                        lambda rid, actor, mid, **kw: facts.append((rid, mid, "completed")))
    monkeypatch.setattr(resident_execution_domain, "_notify_lineage_message_terminal",
                        lambda rid, actor, mid, **kw: facts.append((rid, mid, kw["terminal_status"])))
    resident_execution_domain.run_resident_execution(resident_id, job["continuation_id"])
    for attempt in range(failed_saves):
        pending = resident_execution_work.read(resident_record)
        assert resident_execution_work.is_active(pending)
        assert not resident_execution_work.completion_applied(pending)
        assert facts == [], "failed reconciliation retains work without publishing a false terminal"
        assert pending["finalization_retry"]["attempts"] == attempt + 1
        monkeypatch.setattr(finalization_retry, "time", lambda: pending["finalization_retry"]["retry_at"])
        resident_execution_domain.run_resident_execution(resident_id, pending["continuation_id"])
    assert delivered == [job["execution_id"]], "finalization must not resubmit the provider turn"
    assert repository.input_state(resident_id, message_id)["state"] == "completed"
    assert facts == [(resident_id, message_id, "completed")]
    assert resident_execution_work.outcome(resident_execution_work.read(resident_record)) != "failed"
    assert resident_execution_work.read(resident_record) == {}


def test_exiting_continuation_rewakes_job_persisted_during_shutdown(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """续接退出时重新唤醒关闭期间持久化的任务"""
    resident_id = str(resident_record["resident_id"])
    notifications: list[str] = []
    resident_execution_work.track_current_thread(resident_record)
    resident_execution_work.write(
        resident_record,
        {
            'execution_id': "job_shutdown_rewake",
            "actor": "CASE-A",
            "status": "queued",
            "queue_reason": "starting",
            "queue": [],
        },
    )
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda target_id: notifications.append(str(target_id)),
    )

    resident_execution_domain.finish_resident_continuation(resident_id)

    assert resident_execution_work.thread(resident_record) is None
    assert notifications == [resident_id]


def test_exiting_continuation_wakes_the_next_job(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """续接退出清除线程并唤醒下一任务"""
    resident_id = str(resident_record["resident_id"])
    notifications: list[str] = []
    resident_execution_work.track_current_thread(resident_record)
    resident_execution_work.write(
        resident_record,
        {
            'execution_id': "job_release_after_dev",
            "actor": "CASE-A",
            "status": "queued",
            "queue_reason": "starting",
            "queue": [],
        },
    )
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda target_id: notifications.append(str(target_id)),
    )

    resident_execution_domain.finish_resident_continuation(resident_id)

    assert resident_execution_work.thread(resident_record) is None
    assert notifications == [resident_id]


def test_execution_projection_failure_is_quarantined_without_terminalizing_execution(
    tmp_path, monkeypatch: pytest.MonkeyPatch, request,
) -> None:
    """执行投影失败被隔离记录且不改变执行终态"""
    from tests.support.execution_layer_test_support import bind_test_execution_owner

    bind_test_execution_owner(tmp_path, monkeypatch, request)
    recorded: list[tuple[str, int]] = []
    advanced: list[int] = []

    class Service:
        @staticmethod
        def wait(_execution_id, **kwargs):
            assert kwargs["after_sequence"] == 11
            kwargs["on_snapshot"]({"status": "running"})
            kwargs["on_events"]([{
                "sequence": 17,
                "type": "provider_event",
                "details": {},
            }])
            return {"status": "completed", "result": {"status": "completed"}}

    monkeypatch.setattr(
        resident_execution_engine_domain,
        "_project_resident_execution_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ValueError("Conversation message identity refers to different immutable content")
        ),
    )
    monkeypatch.setattr(
        resident_execution_engine_domain,
        "_record_resident_projection_error",
        lambda *_args, event_sequence=0, **_kwargs: (
            recorded.append((str(_args[1]), event_sequence))
            or {"message": str(_args[2]), "event_sequence": event_sequence}
        ),
    )
    monkeypatch.setattr(
        resident_execution_engine_domain,
        "_resident_execution_event_cursor",
        lambda *_args: 11,
    )
    monkeypatch.setattr(
        resident_execution_engine_domain,
        "_advance_resident_execution_event_cursor",
        lambda *_args: advanced.append(int(_args[-1])),
    )

    snapshot = resident_execution_engine_domain.wait_for_resident_execution(
        Service(),
        execution_id="execution-000000000000000000000706",
        actor="sample_admin",
        resident_id="resident_000000000706",

    )

    assert snapshot["status"] == "completed"
    assert snapshot["projection_errors"] == [{
        "message": "Conversation message identity refers to different immutable content",
        "event_sequence": 0,
    }]
    assert recorded == [("execution-000000000000000000000706", 0)]
    assert advanced == [17]


@pytest.mark.parametrize("reply_kind", ["provider-items", "no-items", "antigravity-notice"])
def test_completed_resident_turn_reuses_its_stable_final_message(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    reply_kind: str,
) -> None:
    """Resident 完成轮复用稳定最终消息并按顺序发布终态"""
    repository = resident_conversation_stream.get_repository()
    resident_id = str(resident_record["resident_id"])
    user_message = resident_input_queue_domain.resident_user_message(
        resident_id, "question", "CASE-A", message_id="msg_" + "9" * 32,
    )
    repository.commit_user_message(resident_id, user_message)
    execution_id = "execution-" + "9" * 24
    job = {

        "user_message_id": user_message["message_id"],
        "execution_id": execution_id,
        "status": "running",
        "actor": "CASE-A",
        "queue": [],
     "submitted_at": "2026-10-14T00:00:00Z"}
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    provider = "antigravity" if reply_kind == "antigravity-notice" else "codex"
    monkeypatch.setattr(resident_execution_domain.resident_backend, "execution_provider", lambda record: provider)
    resident_execution_work.write(resident_record, job)
    request = ExecutionRequest.new(
        actor="CASE-A", prompt="continue", provider=provider, service_type="agent_session", operation="turn",
        session=SessionOptions(mode="persistent", binding_id="resident:main"),
    )

    outputs = [
        {"output_id": "msg_" + "a" * 32, "text": "先给出结论", "phase": "final_answer", "created_at": "2026-08-16T23:57:00Z"},
        {"output_id": "msg_" + "b" * 32, "text": "补充说明", "phase": "commentary", "created_at": "2026-08-16T23:59:00Z"},
    ] if reply_kind == "provider-items" else []
    monkeypatch.setattr(resident_execution_engine_domain.execution_events.ExecutionActivityProjection,
                        "read", lambda self: {"outputs": outputs, "runtime_details": []})
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    store = get_agent_data_store()
    store.begin_execution(execution_id=execution_id, agent_id=resident_id,
                          actor_ref="CASE-A", provider=provider, started_at="2026-08-16T23:56:00Z")
    for item in outputs:
        store.put_segment(
            segment_id="segment_" + item["output_id"][4:], segment_type="model", content=item["text"],
            status="completed", finished_at=item["created_at"], created_by_agent_id=resident_id,
            created_by_actor_ref=resident_id, execution_id=execution_id,
            metadata={"kind": item["phase"], "message": {
                "message_id": item["output_id"], "role": "agent", "author_id": resident_id,
                "execution_id": execution_id, "created_at": item["created_at"],
                "reply_to_message_id": user_message["message_id"], "parts": [{"type": "text"}],
            }},
        )

    def wait_for_result(*args, **kwargs):
        snapshot = {
            "status": "completed",
            "scheduler": {"updated_at": "2026-08-17T00:00:00Z"},
            "result": {
                "status": "completed",
                "backend_session_id": "019f0000-0000-7000-8000-000000000799",
                "output": {"response": {"ok": True}, **({} if reply_kind == "provider-items" else {"message": "obsolete result text"})},
            },
        }
        # Real wait callbacks and repositories run; only the remote provider is
        # substituted. Repeated terminal notifications must not end delivery.
        assert kwargs["on_snapshot"]({"status": "running"})
        if reply_kind == "provider-items":
            assert repository.message(resident_id, outputs[0]["output_id"])
        if reply_kind == "antigravity-notice":
            repository.append_message(resident_id, resident_input_queue_domain.build_message(
                "system", "工具操作已结束", message_id="msg_" + "c" * 32,
                reply_to_message_id=user_message["message_id"], execution_id=execution_id,
            ))
        store.finish_execution(execution_id, status="completed", finished_at=snapshot["scheduler"]["updated_at"])
        assert kwargs["on_snapshot"](snapshot)
        assert kwargs["on_snapshot"](snapshot)
        assert repository.current_projection(resident_id)["state"]["work_state"] == "running"
        return snapshot

    monkeypatch.setattr(
        execution_port, "service", lambda: SimpleNamespace(wait=wait_for_result),
    )
    monkeypatch.setattr(
        resident_execution_domain,
        "_build_resident_execution_request",
        lambda *_args: request,
    )
    monkeypatch.setattr(
        resident_execution_engine_domain,
        "durable_resident_execution_request",
        lambda _record, _job, factory: factory(),
    )
    monkeypatch.setattr(
        resident_execution_engine_domain,
        "bind_or_resume_resident_execution",
        lambda *_args: execution_id,
    )
    before_cursor = repository.current_projection(resident_id)["cursor"]
    if reply_kind in {"no-items", "antigravity-notice"}:
        with pytest.raises(RuntimeError, match="no model reply in the Resident trace"):
            _deliver_session(resident_record, job)
        expected = [user_message["message_id"]]
        if reply_kind == "antigravity-notice":
            expected.append("msg_" + "c" * 32)
        assert [item["message_id"] for item in repository.read_messages(resident_id)] == expected
        return

    first_outcome = _deliver_session(
        resident_record,
        job,
    )
    bootstrapped = resident_execution_domain.complete_bootstrap_codex_session(resident_record, job)
    assert bootstrapped["session_state"] == "active"
    first = dict(first_outcome.assistant_message or {})
    assert first["message_id"] == outputs[-1]["output_id"]
    assert _message_text(first) == "补充说明"
    assert first["created_at"] == outputs[-1]["created_at"]
    assert first["generation_source"]["execution_id"] == execution_id
    assert first["generation_source"]["provider"] == "codex"
    appended = [
        event
        for event in repository.events_after(resident_id, before_cursor)["events"]
        if event["event_type"] == "conversation.message.appended"
        and event["payload"]["message"]["message_id"] == first["message_id"]
    ]
    assert len(appended) == 1
    stored = repository.read_messages(resident_id)
    assert [item["message_id"] for item in stored].count(first["message_id"]) == 1

    resident_execution_domain._mark_completion_applied(job, resident_domain_common.now_iso())
    resident_execution_work.write(resident_record, job)
    events = repository.events_after(resident_id, before_cursor)["events"]
    completed = [
        event for event in events
        if event["event_type"] == "resident.input.state.changed"
        and event["payload"]["input_state"]["state"] == "completed"
    ]
    idle = [
        event for event in events
        if event["event_type"] == "resident.state.changed"
        and event["payload"]["state"]["work_state"] == "idle"
    ]
    # Work projection refreshes may republish a completed input. The stable
    # reply identity and single transition to idle must remain unchanged.
    assert completed and len(idle) == 1
    assert all(event["payload"]["input_state"]["reply_message_ids"] == [first["message_id"]]
               for event in completed)
    assert appended[0]["cursor"] < completed[0]["cursor"] < idle[0]["cursor"]


def test_worker_completion_notifies_exact_resident_identity(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """工作完成清空任务后通知准确的 Resident 身份"""
    resident_id = str(resident_record["resident_id"])
    continuation_id = "resident-continuation:test-main-identity"
    user_message_id = "msg_dddddddddddddddddddddddddddddddd"
    job = {
        'execution_id': "job_main_identity",
        "user_message_id": user_message_id,
        "actor": "CASE-A",
        "status": "running",
        "continuation_id": continuation_id,
        "queue": [],
    }
    resident_execution_work.write(resident_record, job)
    resident_lifecycle_domain.append_conversation_message(resident_id, {
        "message_id": user_message_id,
        "role": "user",
        "author_id": "CASE-A",
        "content_parts": [{"type": "text", "text": "完成主会话"}],
        "created_at": "2026-08-12T13:55:59Z",
    })
    completion_resident_ids: list[str] = []

    def record_completion(completed_resident_id, *_args, **_kwargs):
        assert resident_execution_work.read(resident_record) == {}
        completion_resident_ids.append(str(completed_resident_id))

    def send_resident(record, _job):
        assistant = {
            "message_id": "msg_0123456789abcdef",
            "role": "agent",
            "content_parts": [{"type": "text", "text": "完成"}],
            "created_at": "2026-08-12T13:56:00Z",
        }
        resident_lifecycle_domain.append_conversation_message(resident_id, assistant)
        return assistant, {**record, "last_error": ""}

    monkeypatch.setattr(resident_execution_domain, "send_to_resident_backend", send_resident)
    monkeypatch.setattr(
        resident_execution_domain,
        "_notify_lineage_message_completed",
        record_completion,
    )

    resident_execution_domain.run_resident_execution(resident_id, continuation_id)

    assert completion_resident_ids == [resident_id]
    assert resident_execution_work.read(resident_record) == {}
    messages = resident_conversation_stream.get_repository().read_messages(
        resident_id
    )
    assert [item["role"] for item in messages] == ["user", "agent"]
    assert _message_text(messages[-1]) == "完成"


def test_resident_send_publishes_nothing_before_turn_persistence(
    resident_record: dict[str, object],
) -> None:
    """Resident 轮次持久化失败时不发布消息且可原键重试"""
    resident_id = str(resident_record["resident_id"])
    message_id = "msg_0123456789abcdef0123456789abcdef"
    with (
        mock.patch.object(
            resident_session_backend_domain,
            "handle_resident_native_command",
            return_value={},
        ),
        mock.patch.object(
            slash_commands,
            "handle_slash_command",
            return_value={"handled": False},
        ),
        mock.patch.object(resident_intake_domain, "resolve_context_refs", return_value={}),
        mock.patch.object(
            resident_execution_work,
            "write",
            side_effect=RuntimeError("process interrupted"),
        ),
        mock.patch.object(
            resident_intake_domain,
            "last_user_message_text",
            side_effect=AssertionError("ordinary messages must not read history"),
        ),
    ):
        with pytest.raises(RuntimeError, match="process interrupted"):
            _published_delivery(backend.deliver_resident_message_content(
                resident_id,
                "CASE-A",
                "survive restart",
                message_id=message_id,
            ))

    messages = resident_conversation_stream.get_repository().read_messages(
        resident_id
    )
    assert messages == []

    recovered = resident_execution_work.read(resident_record)
    assert recovered == {}

    with (
        mock.patch.object(
            resident_session_backend_domain,
            "handle_resident_native_command",
            return_value={},
        ),
        mock.patch.object(
            slash_commands,
            "handle_slash_command",
            return_value={"handled": False},
        ),
        mock.patch.object(resident_intake_domain, "resolve_context_refs", return_value={}),
        mock.patch.object(
            resident_intake_domain,
            "last_user_message_text",
            side_effect=AssertionError("ordinary messages must not read history"),
        ),
    ):
        retried = _published_delivery(backend.deliver_resident_message_content(
            resident_id,
            "CASE-A",
            "survive restart",
            message_id=message_id,
        ))

    assert retried["message"]["message_id"] == message_id
    assert retried["input_state"]["state"] == "running"
    assert retried["state"]["work_phase"] == "starting_session"
    assert resident_execution_work.read(resident_record)["user_message_id"] == message_id


def test_similar_failed_message_accepts_a_new_retry_job_generation(
    resident_record: dict[str, object],
) -> None:
    """失败后收到相同内容时创建新执行并清除旧轮状态"""
    failed = {

        "user_message_id": "message_failed_previous_generation",
        "raw_message": "repeat this exact role prompt",
        "effective_message": "repeat this exact role prompt",
        "message": "repeat this exact role prompt",
        "actor": "CASE-A",
        "outcome": "failed",
        "error": "previous attempt failed",
        "finished_at": "2026-07-29T12:00:00Z",
        "updated_at": "2026-07-29T12:00:00Z",
        "execution_id": "execution-previous-attempt",
        'execution_id': "execution-previous-attempt",
        "execution_request": {"execution_id": "execution-previous-attempt"},
        "failure_message_id": "runtime-error-job_failed_previous_generation",
        "failure_message_persisted_at": "2026-07-29T12:00:00Z",
        "continuation_id": "resident-continuation:previous-attempt",
        "continuation_started_at": "2026-07-29T11:59:00Z",
        "completion_applied_at": "2026-07-29T12:00:00Z",
        "completion_applied_execution_id": "execution-previous-attempt",
        "queue": [],
     "submitted_at": "2026-10-14T00:00:00Z"}
    resident_execution_work.write(resident_record, failed)
    submit = mock.Mock()

    with (
        mock.patch.object(
            resident_session_backend_domain,
            "handle_resident_native_command",
            return_value={},
        ),
        mock.patch.object(
            slash_commands,
            "handle_slash_command",
            return_value={"handled": False},
        ),
        mock.patch.object(resident_intake_domain, "resolve_context_refs", return_value={}),
    ):
        result = _published_delivery(backend.deliver_resident_message_content(
            "resident_aaaaaaaaaaaa",
            "CASE-A",
            "repeat this exact role prompt",
        ))

    message_id = str(resident_execution_work.read(resident_record)['execution_id'])
    assert result["resident_id"] == "resident_aaaaaaaaaaaa"
    assert result["message"]["message_id"] == result["message_id"]
    assert result["input_state"]["state"] == "running"
    assert result["state"]["work_phase"] == "starting_session"
    assert message_id.startswith("execution-")
    assert message_id != failed['execution_id']
    stored = resident_execution_work.read(resident_record)
    assert stored['execution_id'] == message_id
    assert stored["execution_id"] == message_id
    assert not stored.get("submitted_at")
    assert stored['execution_id'] != "execution-previous-attempt"
    assert stored.get("execution_request", {}).get("execution_id") != (
        "execution-previous-attempt"
    )
    assert "failure_message_id" not in stored
    assert "failure_message_persisted_at" not in stored
    assert "continuation_id" not in stored
    assert "continuation_started_at" not in stored
    assert "completion_applied_at" not in stored
    assert "completion_applied_execution_id" not in stored
    submit.assert_not_called()
    submitted = stored
    assert submitted['execution_id'] == message_id
    assert stored["raw_message"] == "repeat this exact role prompt"


def test_job_projection_and_binding_run_after_the_resident_lock(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任务投影和绑定通知在 Resident 状态锁释放后执行"""
    from management_portal.society_service import invariant_locks

    resident_id = str(resident_record["resident_id"])
    observed: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        resident_execution_work,
        "publish_conversation_state",
        lambda *_args, **_kwargs: observed.append(
            ("projection", invariant_locks.lock_held())
        ),
    )
    monkeypatch.setattr(resident_execution_work, "notify_changed", lambda *_args: None)
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda _resident_id: observed.append(
            ("binding", invariant_locks.lock_held())
        ),
    )

    with resident_record_domain.state_lock(resident_id):
        resident_execution_work.write(resident_record, {

            "execution_id": "execution-" + "a" * 24,
            "actor": "CASE-A",
         "submitted_at": "2026-10-14T00:00:00Z"})
        assert observed == []

    assert observed == [("projection", False), ("binding", False)]


def test_execution_message_append_runs_outside_the_execution_work_lock(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """执行消息追加在执行工作锁外进行并清除投影意图"""
    from management_portal.society_service import invariant_locks

    resident_id = str(resident_record["resident_id"])
    job_id = "job_message_after_unlock"
    execution_id = "execution-" + "b" * 24
    resident_execution_work.write(resident_record, {

        "execution_id": execution_id,
        "actor": "CASE-A",
     "submitted_at": "2026-10-14T00:00:00Z"})
    append = resident_lifecycle_domain.append_conversation_message
    observed: list[bool] = []

    def append_after_unlock(*args, **kwargs):
        observed.append(invariant_locks.lock_held())
        return append(*args, **kwargs)

    monkeypatch.setattr(
        resident_lifecycle_domain,
        "append_conversation_message",
        append_after_unlock,
    )
    persisted = resident_execution_engine_domain.persist_execution_display_messages(
        resident_id,

        execution_id,
        [{
            "output_id": "msg_" + "e" * 32,
            "phase": "commentary",
            "text": "project after the Job commit",
        }],
    )

    assert len(persisted) == 1
    assert observed == [False]
    assert not resident_execution_work.read(resident_record).get(
        resident_execution_work.CONVERSATION_PROJECTION_INTENTS
    )


def test_failed_job_projection_does_not_suppress_change_or_binding(
    resident_record: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任务投影失败仍发送变化与绑定通知"""
    resident_id = str(resident_record["resident_id"])
    observed: list[str] = []

    def projection_failure(*_args, **_kwargs):
        observed.append("projection")
        raise RuntimeError("projection unavailable")

    monkeypatch.setattr(
        resident_execution_work,
        "publish_conversation_state",
        projection_failure,
    )
    monkeypatch.setattr(
        resident_execution_work,
        "notify_changed",
        lambda *_args: observed.append("change"),
    )
    monkeypatch.setattr(
        lifecycle,
        "notify_execution_binding",
        lambda *_args: observed.append("binding"),
    )

    with pytest.raises(RuntimeError, match="projection unavailable"):
        with resident_record_domain.state_lock(resident_id):
            resident_execution_work.write(resident_record, {

                "execution_id": "execution-" + "c" * 24,
                "actor": "CASE-A",
             "submitted_at": "2026-10-14T00:00:00Z"})

    assert observed == ["projection", "change", "binding"]


def test_general_job_writes_cannot_drop_or_resurrect_projection_intents(
    resident_record: dict[str, object],
) -> None:
    """普通任务写入不能丢弃或复活对话投影意图"""
    resident_id = str(resident_record["resident_id"])
    job_id = "job_projection_intent_owner"
    execution_id = "execution-" + "d" * 24
    resident_execution_work.write(resident_record, {

        "execution_id": execution_id,
        "actor": "CASE-A",
     "submitted_at": "2026-10-14T00:00:00Z"})
    projected_message = resident_input_queue_domain.build_message(
        "agent",
        "authorized projection",
        message_id="msg_" + "f" * 32,
    )
    with resident_record_domain.state_lock(resident_id):
        assert resident_execution_work.authorize_conversation_projection(
            resident_record,

            execution_id=execution_id,
            message=projected_message,
        )
        stale_without_intent = {

            "execution_id": execution_id,
            "actor": "CASE-A",
         "submitted_at": "2026-10-14T00:00:00Z"}
        resident_execution_work.write(resident_record, stale_without_intent)
    authorized = resident_execution_work.read(resident_record)
    assert projected_message["message_id"] in authorized[
        resident_execution_work.CONVERSATION_PROJECTION_INTENTS
    ]
    stale_with_intent = dict(authorized)
    with resident_record_domain.state_lock(resident_id):
        resident_execution_work.complete_conversation_projection(
            resident_record,

            execution_id=execution_id,
            message_id=projected_message["message_id"],
        )
        resident_execution_work.write(resident_record, stale_with_intent)
    assert not resident_execution_work.read(resident_record).get(
        resident_execution_work.CONVERSATION_PROJECTION_INTENTS
    )


def test_finalizer_logs_first_stack_after_two_hundred_distinct_errors(resident_record, caplog):
    rid = resident_record["resident_id"]
    job = {"execution_id": "execution-many-errors", "actor": "CASE-A", "queue": [],
           **resident_execution_work.continuation_fields(resident_record)}
    resident_execution_work.write(resident_record, job)

    for index in [*range(201), 200, 0]:
        try:
            raise ValueError(f"failure {index}")
        except ValueError as exc:
            finalization_retry.record_failure(rid, job, exc, "cancelled")

    records = [record for record in caplog.records if record.name == finalization_retry.__name__]
    assert [bool(record.exc_info and record.exc_info[2]) for record in records] == [True] * 201 + [False, False]
    assert "attempt 203" in records[-1].getMessage()


def test_cancelled_finalizer_backoff_circuit_and_restart(resident_record, monkeypatch, caplog):
    """Repeated cancellation finalization errors block only the original turn until restart."""
    from management_portal.society_service.isa.execution import list_resident_states

    rid = resident_record["resident_id"]
    repository = resident_conversation_stream.get_repository()
    job = {"execution_id": "execution-stopped-before-dispatch", "actor": "CASE-A",
           "stop_requested_at": "2026-11-01T00:00:00Z", "queue": [],
           **resident_execution_work.continuation_fields(resident_record)}
    resident_execution_work.write(resident_record, job)
    now = [finalization_retry.PROCESS_STARTED_AT + 1]
    monkeypatch.setattr(finalization_retry, "time", lambda: now[0])
    attempt = mock.Mock(side_effect=[ValueError("same failure"), ValueError("changed"), *[
        ValueError("same failure") for _ in range(finalization_retry.MAX_IDENTICAL_FAILURES)
    ]])
    real_finalizer = resident_execution_domain.apply_cancelled_continuation
    monkeypatch.setattr(resident_execution_domain, "apply_cancelled_continuation", attempt)
    monkeypatch.setattr(resident_execution_domain, "send_to_resident_backend",
                        lambda *_: pytest.fail("a finalization retry must not dispatch a new turn"))
    for index in range(2 + finalization_retry.MAX_IDENTICAL_FAILURES):
        resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
        pending = resident_execution_work.read(resident_record)
        retry = pending["finalization_retry"]
        assert retry["attempts"] == index + 1
        assert retry["consecutive"] == max(1, index - 1)
        resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
        assert attempt.call_count == index + 1
        assert not resident_execution_work.continuation_needed(resident_record, pending)
        if "retry_at" in retry:
            resumed = resident_execution_domain.resume_resident_execution(rid)
            assert resumed["residents"] == 0 and resumed["retry_at"] == retry["retry_at"]
            assert retry["retry_at"] - now[0] == 5 * 2 ** index
            now[0] = retry["retry_at"]

    logs = [record for record in caplog.records if record.name == finalization_retry.__name__]
    assert [bool(record.exc_info) for record in logs] == [True, True, False, False, False, False, False]
    assert "consecutive 5, retries stopped" in logs[-1].getMessage()
    args = {"resident_ids": [rid], "include_viewer_state": False}
    state = list_resident_states(SimpleNamespace(argument=args.get, caller="CASE-A"))["states"][0]["state"]
    assert (state["work_state"], state["error"]) == ("finalization_failed", "ValueError: same failure")
    from management_portal.society_service.resident import delivery_work
    delivery_work.drain(rid)
    assert repository.published_state(rid)["error"] == state["error"]
    now[0] += 3600
    assert finalization_retry.retry_wait(pending) is None

    monkeypatch.setattr(finalization_retry, "PROCESS_STARTED_AT", now[0])
    assert resident_execution_work.continuation_needed(resident_record, pending)
    # Restart gets a full new retry budget through the normal recovery scan.
    attempt.side_effect = ValueError("same failure")
    monkeypatch.setattr(resident_execution_domain, "start_resident_continuation",
                        lambda record, cid: resident_execution_domain.run_resident_execution(record["resident_id"], cid))
    assert resident_execution_domain.resume_pending_resident_executions()["residents"] == 1
    next_round = resident_execution_work.read(resident_record)["finalization_retry"]
    assert (next_round["attempts"], next_round["consecutive"], next_round["retry_at"]) == (1, 1, now[0] + 5)
    scan = resident_execution_domain.resume_pending_resident_executions()
    assert scan["retry_times"] == {rid: next_round["retry_at"]} and scan["residents"] == 0
    now[0] += 5
    monkeypatch.setattr(resident_execution_domain, "apply_cancelled_continuation", real_finalizer)
    resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    assert resident_execution_work.read(resident_record) == {}
    assert repository.current_state(rid)["work_state"] == "idle"


def test_failed_finalizer_retries_original_error_without_resubmission(resident_record, monkeypatch):
    """A failed error-notice write retries the original backend failure and its metadata."""
    rid = resident_record["resident_id"]
    job = {"execution_id": "execution-failed-notice", "actor": "CASE-A", "queue": [],
           **resident_execution_work.continuation_fields(resident_record)}
    resident_execution_work.write(resident_record, job)
    backend_failure = resident_domain_common.ResidentExecutionFailed(
        {"error": "backend refused", "error_code": "some_code", "error_details": {"provider": "test"}}, "",
    )
    send = mock.Mock(side_effect=backend_failure)
    monkeypatch.setattr(resident_execution_domain, "send_to_resident_backend", send)
    save = resident_input_queue_domain.persist_failed_execution_message
    with monkeypatch.context() as patch:
        patch.setattr(resident_input_queue_domain, "persist_failed_execution_message",
                      mock.Mock(side_effect=ValueError("cannot append notice")))
        resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    retry = resident_execution_work.read(resident_record)["finalization_retry"]
    monkeypatch.setattr(finalization_retry, "time", lambda: retry["retry_at"])
    persist = mock.Mock(wraps=save)
    monkeypatch.setattr(resident_input_queue_domain, "persist_failed_execution_message", persist)
    resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    send.assert_called_once()
    assert persist.call_args.args[3]["code"] == "some_code"
    assert "backend refused" in persist.call_args.args[2]
    assert not resident_execution_work.is_active(resident_execution_work.read(resident_record))


def test_coordinator_wakes_resident_at_persisted_finalization_deadline(monkeypatch):
    """A direct resume arms a single deadline, without waiting for the periodic scan."""
    from management_portal.society_service import coordinator as module

    clock = SimpleNamespace(monotonic=lambda: 100, time=lambda: 150)
    monkeypatch.setattr(module, "time", clock)
    coordinator = module.LineageCoordinator(
        resume_resident=lambda rid: {"retry_at": 155}, resume_residents=dict,
        reconcile_all=dict, reconcile_lineage=lambda lid: {},
    )
    coordinator._recover_resident("resident_aaaaaaaaaaaa")
    assert coordinator._take_pending()[0] == []
    clock.monotonic = lambda: 105
    assert coordinator._take_pending()[0] == ["resident_aaaaaaaaaaaa"]
    assert coordinator._take_pending()[0] == []


@pytest.mark.parametrize("action", ["bootstrap", "compact", "fork_created"])
def test_session_result_finalization_reuses_backend_result(resident_record, monkeypatch, action):
    """A local write failure does not repeat a bootstrap, compact or fork operation."""
    rid = resident_record["resident_id"]
    domain = resident_execution_domain
    job = {"execution_id": "execution-session-operation", "actor": "CASE-A", "queue": [],
           **resident_execution_work.continuation_fields(resident_record)}
    operation, producer, finisher, outcome = {
        "bootstrap": (domain._run_bootstrap_turn, "complete_bootstrap_codex_session", "_finish_bootstrap_turn",
                      {"session_state": "active", "updated_at": "2026-12-01T12:34:56Z"}),
        "compact": (domain._run_compaction, "_compact_resident_backend", "_finish_compaction",
                    ({"last_token_usage": {"total": 3}}, "completed")),
        "fork_created": (domain._create_resident_session, "_created_session_thread", "_apply_created_session",
                         ({"backend_route_id": "provider_route"}, {"usage": {"total": 2}})),
    }[action]
    resident_execution_work.write(resident_record, job)
    produce = mock.Mock(return_value=outcome)
    finish = mock.Mock(side_effect=[ValueError("terminal write failed"), False])
    monkeypatch.setattr(domain, producer, produce)
    monkeypatch.setattr(domain, finisher, finish)
    assert not operation(rid, job["continuation_id"], resident_record, job)
    pending = resident_execution_work.read(resident_record)
    assert pending["finalization_retry"]["action"] == action
    monkeypatch.setattr(finalization_retry, "time", lambda: pending["finalization_retry"]["retry_at"])
    domain.run_resident_execution(rid, job["continuation_id"])
    produce.assert_called_once()
    assert finish.call_count == 2
    assert finish.call_args_list[0].kwargs == finish.call_args_list[1].kwargs


def test_lock_timeout_before_submit_retries_reserved_execution(resident_record, monkeypatch):
    import psycopg
    from management_common.portal.database import portal_database_url

    rid = resident_record["resident_id"]
    job = {"execution_id": "execution-" + "7" * 24, "actor": "CASE-A", "queue": [],
           **resident_execution_work.continuation_fields(resident_record)}
    resident_execution_work.write(resident_record, job)
    submissions = []
    def deliver(record, current):
        submissions.append(current["execution_id"])
        return {"execution_id": current["execution_id"], "created_at": "2026-12-03T09:05:20Z"}, record

    def wait_on_held_lock(record, current):
        with psycopg.connect(portal_database_url()) as waiter:
            waiter.execute("SET LOCAL lock_timeout = '40ms'")
            waiter.execute("SELECT pg_advisory_xact_lock(715837)")

    with psycopg.connect(portal_database_url()) as blocker, monkeypatch.context() as patch:
        blocker.execute("SELECT pg_advisory_xact_lock(715837)")
        patch.setattr(resident_execution_domain, "send_to_resident_backend", wait_on_held_lock)
        resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    pending = resident_execution_work.read(resident_record)
    assert resident_execution_work.is_active(pending)
    assert pending["execution_id"] == job["execution_id"]
    assert not pending.get("failure_message_id")
    monkeypatch.setattr(resident_execution_domain, "send_to_resident_backend", deliver)
    resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    resident_execution_domain.run_resident_execution(rid, job["continuation_id"])
    assert submissions == [job["execution_id"]]
    assert not resident_execution_work.is_active(resident_execution_work.read(resident_record))
