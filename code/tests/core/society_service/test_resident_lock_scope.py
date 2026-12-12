"""The Resident state scope covers Job writes, not the reads around them.

:design: decision_d918ebebc062


:module: resident.identity
"""
from contextlib import contextmanager
from unittest import mock

import pytest

from management_portal.execution import event_projection as execution_events
from management_portal.society_service import invariant_locks; from management_portal.society_service.resident import catalog as resident_catalog, execution_domain as resident_execution_domain, execution_engine_domain as resident_execution_engine_domain, execution_work as resident_execution_work, input_queue_domain as resident_input_queue_domain
from tests.support.resident_execution_test_support import resident_record, track_current_thread  # noqa: F401

EXECUTION_ID = "execution-" + "d" * 24


@pytest.fixture
def bound_job(resident_record):
    resident_execution_work.write(resident_record, {
        "execution_id": EXECUTION_ID, "actor": "CASE-A", "user_message_id": "message-current",
        "submitted_at": "2026-10-16T00:00:00Z",
    })
    return resident_record


def held(resident_id):
    return invariant_locks._depths().get(f"resident:{resident_id}", 0) > 0


def test_execution_polling_takes_no_resident_state_scope(bound_job, monkeypatch):
    """执行轮询不进入 Resident 锁

    检查执行是否仍为当前、是否已请求停止、Send now 回执，读取和推进事件游标，以及没有变化的运行中快照，都不取得 Resident 锁。

    :design-point:
    """
    resident_id = bound_job["resident_id"]
    monkeypatch.setattr(execution_events, "execution_projection_from_execution",
                        lambda *_args, **_kwargs: {"outputs": [], "runtime_details": []})

    @contextmanager
    def forbidden(*_args, **_kwargs):
        pytest.fail("Execution polling waited for the Resident state scope")
        yield

    monkeypatch.setattr(invariant_locks, "resident_lock", forbidden)
    assert resident_execution_engine_domain._resident_execution_still_current(resident_id, EXECUTION_ID)
    assert not resident_execution_engine_domain.resident_execution_cancellation_requested(resident_id, EXECUTION_ID)
    assert resident_input_queue_domain.reconcile_queued_turn_inputs(resident_id, EXECUTION_ID)
    resident_execution_engine_domain._advance_resident_execution_event_cursor(resident_id, EXECUTION_ID, 7)
    resident_execution_engine_domain._advance_resident_execution_event_cursor(resident_id, EXECUTION_ID, 3)
    assert resident_execution_engine_domain._resident_execution_event_cursor(resident_id, EXECUTION_ID) == 7
    resident_execution_engine_domain._project_resident_execution_snapshot(resident_id, EXECUTION_ID, {"status": "running"})


def test_a_terminal_snapshot_still_commits_under_the_state_scope(bound_job, monkeypatch):
    """终态快照仍在 Resident 锁内提交

    快照带来终态时，Job 写入在 Resident 锁内完成并记录终态。

    :design-point:
    """
    resident_id = bound_job["resident_id"]
    monkeypatch.setattr(execution_events, "execution_projection_from_execution",
                        lambda *_args, **_kwargs: {"outputs": [], "runtime_details": []})
    writes = []
    original = resident_execution_work.write
    monkeypatch.setattr(resident_execution_work, "write",
                        lambda record, job, **kwargs: (writes.append(held(resident_id)), original(record, job, **kwargs)))
    resident_execution_engine_domain._project_resident_execution_snapshot(resident_id, EXECUTION_ID, {"status": "completed"})
    assert writes == [True]
    assert resident_execution_work.read(bound_job)["execution_terminal_status"] == "completed"


def test_display_projection_reads_no_resident_record_under_the_state_scope(bound_job, monkeypatch):
    """回复投影在 Resident 锁内不读取完整 Resident 记录

    写入一条执行输出时，授权与确认在锁内只读取执行控制态；写入完成后不留下投影意图。

    :design-point:
    """
    resident_id = bound_job["resident_id"]
    catalog = resident_catalog.get_catalog()
    reads = []
    original = catalog.get
    monkeypatch.setattr(catalog, "get", lambda identifier, **kwargs: (
        reads.append(held(resident_id)), original(identifier, **kwargs))[1])
    output = {"output_id": "msg_" + "e" * 32, "text": "intermediate", "phase": "commentary"}
    messages = resident_execution_engine_domain.persist_execution_display_messages(resident_id, EXECUTION_ID, [output])
    assert [message["message_id"] for message in messages] == [output["output_id"]]
    assert True not in reads
    assert not resident_execution_work.read(bound_job).get(resident_execution_work.CONVERSATION_PROJECTION_INTENTS)


def test_resume_with_an_attached_waiter_takes_no_resident_state_scope(bound_job, monkeypatch):
    """已有完成等待者时恢复不进入 Resident 锁

    Resident 已有存活的完成等待者时，恢复调用在锁外判断无需挂接并直接返回。

    :design-point:
    """
    track_current_thread(bound_job)
    try:
        @contextmanager
        def forbidden(*_args, **_kwargs):
            pytest.fail("A resume with an attached waiter waited for the Resident state scope")
            yield

        monkeypatch.setattr(invariant_locks, "resident_lock", forbidden)
        started = resident_execution_domain.resume_resident_execution(bound_job["resident_id"])
    finally:
        resident_execution_work.finish_current_thread(bound_job)
    assert started["residents"] == 0


@pytest.mark.parametrize("running,intake_open,error,expects_lock", [
    (True, True, "", False),
    (True, False, "", False),
    (False, False, "", False),
    (False, True, "", True),
    (True, True, "stale", True),
])
def test_resume_with_waiting_mail_only_locks_for_a_possible_change(
    monkeypatch, running, intake_open, error, expects_lock,
):
    from contextlib import nullcontext

    domain = resident_execution_domain
    engine = domain.resident_execution_engine_domain
    record = {"resident_id": "resident_aabbccddeeff", "intake_open": intake_open, "last_error": error}
    control = {"queue": [{"user_message_id": "waiting"}]}
    if running:
        control["execution_id"] = "running"
    monkeypatch.setattr(domain, "_active_resident_continuations", lambda: 1)
    monkeypatch.setattr(engine, "resident_record_for_execution", lambda rid: record)
    monkeypatch.setattr(domain.resident_catalog, "registration_ready", lambda r: True)
    monkeypatch.setattr(engine, "read_resident_execution_control", lambda rid: control)
    monkeypatch.setattr(resident_execution_work, "continuation_running", lambda r: running)
    lock = mock.Mock(side_effect=lambda rid: nullcontext())
    monkeypatch.setattr(domain.resident_record_domain, "state_lock", lock)
    prepare = mock.Mock(return_value=None)
    monkeypatch.setattr(domain, "_prepare_resident_continuation", prepare)
    assert domain.resume_resident_execution(record["resident_id"])["residents"] == 0
    assert lock.call_count == prepare.call_count == int(expects_lock)


def test_open_resident_resumes_without_account_observations(resident_record, monkeypatch):
    from management_portal.society_service.domain_ports import execution_port

    resident_id = resident_record["resident_id"]
    resident_execution_work.write(resident_record, {"execution_id": EXECUTION_ID, "actor": "CASE-A", "queue": []})
    service = mock.Mock()
    service.accounts.side_effect = AssertionError("resume must not query account quotas")
    service.binding_quota_states.side_effect = AssertionError("resume must not consult a quota gate")
    monkeypatch.setattr(execution_port, "service", lambda: service)
    monkeypatch.setattr(resident_execution_domain, "start_resident_continuation", mock.Mock())
    assert resident_execution_domain.resume_resident_execution(resident_id)["residents"] == 1
    service.accounts.assert_not_called()
    service.binding_quota_states.assert_not_called()
