"""Conversation receipt, stream and execution publication in isolated PostgreSQL.

:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from management_common.postgres.database import PostgresConnection
from management_portal.execution import transaction_facts
from management_portal.society_service import background_tasks as jobs
from management_portal.society_service.family import maintenance_store
from management_portal.society_service.resident.conversation_stream import get_repository
from tests.support.family_test_support import set_role
from tests.support.resident_execution_test_support import resident_record  # noqa: F401
from tests.support.conversation_projection_authority_test_support import RESIDENT, conversation_repository  # noqa: F401


def test_receipt_and_cursor_rollback_and_replay(conversation_repository, tmp_path, monkeypatch):
    """首次接纳与事件一起回滚，重试和迟到的重复接纳不占游标。"""
    repo = conversation_repository(tmp_path)
    db = repo.state_store.database
    with pytest.raises(RuntimeError, match="abort admission"), db.transaction() as connection:
        repo.record_accepted_input(connection, RESIDENT, "m1")
        raise RuntimeError("abort admission")
    assert repo.events_after(RESIDENT, 0)["cursor"] == 0
    with pytest.raises(KeyError):
        repo.input_status(RESIDENT, "m1")

    calls = []
    execute = PostgresConnection.execute

    def count(connection, *args, **kwargs):
        calls.append(connection)
        return execute(connection, *args, **kwargs)

    with db.transaction() as connection, monkeypatch.context() as patch:
        patch.setattr(PostgresConnection, "execute", count)
        repo.record_accepted_input(connection, RESIDENT, "m1")
        assert len(calls) == 1
        calls.clear()
        repo.record_accepted_input(connection, RESIDENT, "m1")
        assert len(calls) == 1
    first = repo.events_after(RESIDENT, 0, arrivals_only=True)
    assert first["cursor"] == 1
    assert first["events"][0]["payload"]["input_state"] == repo.input_status(RESIDENT, "m1")
    repo.set_input_state(RESIDENT, "m1", "cancelled")
    with db.transaction() as connection:
        repo.record_accepted_input(connection, RESIDENT, "m1")
        repo.record_accepted_input(connection, RESIDENT, "m2")
    assert repo.input_status(RESIDENT, "m1")["state"] == "cancelled"
    rest = repo.events_after(RESIDENT, 1, arrivals_only=True)
    assert [(e["cursor"], e["payload"]["input_state"]["state"]) for e in rest["events"]] == [
        (2, "cancelled"), (3, "queued"),
    ]


def test_concurrent_first_receipts_advance_once_per_input(conversation_repository, tmp_path):
    """并发创建对话时，相同消息只写一次，不同消息按连续游标续读。"""
    repo = conversation_repository(tmp_path)
    messages = ["first", "second", "first", "third"]
    ready = Barrier(len(messages))

    def admit(mid):
        with repo.state_store.database.transaction() as connection:
            ready.wait(timeout=5)
            repo.record_accepted_input(connection, RESIDENT, mid)

    with ThreadPoolExecutor(max_workers=len(messages)) as pool:
        list(pool.map(admit, messages))
    stream = repo.events_after(RESIDENT, 0, arrivals_only=True)
    assert stream["cursor"] == 3
    assert [e["cursor"] for e in stream["events"]] == [1, 2, 3]
    assert {e["payload"]["input_state"]["message_id"] for e in stream["events"]} == set(messages)


def test_work_delta_batch_never_replays_delivery(conversation_repository, tmp_path, monkeypatch):
    """工作批量变化只发新事实，重复发布不再调度 Family。"""
    repo = conversation_repository(tmp_path)
    with repo.state_store.database.transaction() as connection:
        for mid in ("b", "a"):
            repo.record_accepted_input(connection, RESIDENT, mid)
    facts = {mid: {"state": "running"} for mid in ("b", "a")}
    monkeypatch.setattr(transaction_facts, "execution_input_work_states", lambda *args: facts)

    def forbidden(*args, **kwargs):
        pytest.fail("Work-only events must not repeat delivery duties")

    monkeypatch.setattr(maintenance_store, "observe", forbidden)
    repo.inputs.publish_execution_work(RESIDENT, "e")
    repo.inputs.publish_execution_work(RESIDENT, "e")
    facts["a"] = {"state": "completed"}
    repo.inputs.publish_execution_work(RESIDENT, "e")
    stream = repo.events_after(RESIDENT, 2, arrivals_only=True)
    assert stream["cursor"] == 5
    assert [event["cursor"] for event in stream["events"]] == [3, 4, 5]
    values = [event["payload"]["input_state"] for event in stream["events"]]
    assert [(v["message_id"], v["work"]["state"]) for v in values] == [
        ("a", "running"), ("b", "running"), ("a", "completed"),
    ]
    assert repo.input_status(RESIDENT, "a")["state"] == "queued"


def test_family_receipt_and_duty_commit_together(resident_record):
    """接纳与 Family 恢复任务同事务提交，重放保持任务身份。"""
    repo = get_repository()
    db = repo.state_store.database
    rid, mid, fid = resident_record["resident_id"], "msg_" + "4" * 32, "fbi_aaaaaaaaaaaa"
    set_role(rid, family_id=fid, role="member")
    key = (fid, rid, mid, "recovery")
    with pytest.raises(RuntimeError, match="abort family admission"), db.transaction() as c:
        repo.record_accepted_input(c, rid, mid)
        assert jobs.current(c, jobs.DUTY, key)
        raise RuntimeError("abort family admission")
    with db.transaction() as c:
        assert jobs.current(c, jobs.DUTY, key) is None
        repo.record_accepted_input(c, rid, mid)
        task = jobs.current(c, jobs.DUTY, key)
    with db.transaction() as c:
        repo.record_accepted_input(c, rid, mid)
        assert jobs.current(c, jobs.DUTY, key)["task_id"] == task["task_id"]
    repo.set_input_state(rid, mid, "cancelled")
    with db.transaction() as c:
        assert jobs.current(c, jobs.DUTY, key) is None
