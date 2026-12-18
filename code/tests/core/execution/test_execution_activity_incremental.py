""":design: decision_c524c775e0be

:module: execution.service
"""
from __future__ import annotations


from tests.support.execution_activity_incremental_test_support import EXECUTION_ID, _record, start_execution, emit_activity
from management_portal.execution import event_projection as projection
from management_common.portal.database import portal_database


def test_recovery_acknowledges_only_observed_messages():
    start_execution()
    emit_activity(_record(1))
    reader = projection.ExecutionActivityProjection(EXECUTION_ID)
    observed = reader.read()
    assert [o["text"] for o in observed["outputs"]] == ["message-1"]
    assert projection.ExecutionActivityProjection(EXECUTION_ID).read() == observed
    emit_activity(_record(2))
    reader.acknowledge([{"message_id": observed["outputs"][0]["output_id"]}])
    assert [o["text"] for o in reader.read()["outputs"]] == ["message-2"]
    reader.acknowledge()
    assert not reader.read()["outputs"]


def test_activity_is_bounded_and_transactional():
    start_execution()
    for index in range(20):
        emit_activity(_record(index, kind="tool"))
    with portal_database(schema="execution_runtime").connect() as connection:
        from management_portal.execution.scheduler.activity import store_activity
        store_activity(connection, projection.project_events([_record(99)], EXECUTION_ID))
        connection.rollback()
        row = connection.execute("SELECT count(*) AS n FROM execution_activity_cards "
                                 "WHERE execution_id=%s", (EXECUTION_ID,)).fetchone()
        assert row["n"] == 14
    snapshot = projection.ExecutionActivityProjection(EXECUTION_ID).read()
    assert not snapshot["outputs"]
    assert [item["content"] for item in snapshot["runtime_details"]] == [f"message-{i}" for i in range(6, 20)]


def _subagent(method: str, status: str, steps: int, *, end_id: str = "live", at: int = 0) -> dict:
    from management_common.provider.subagent_runs import run_item

    run = {"tool_use_id": "toolu_a", "description": "Survey", "status": status, "end_id": end_id,
           "items": [{"kind": "tool", "tool_name": "Bash", "input": {"command": f"step {n}"}} for n in range(steps)]}
    return {"method": method, "execution_id": EXECUTION_ID, "timestamp": f"2026-10-09T15:00:{at:02d}Z",
            "params": {"turnId": "t", "item": run_item(run, turn_id="t", live=method == "subagent/progress")}}


def test_a_running_subagent_is_one_live_activity_until_its_card_is_a_message():
    """运行中的子 agent 是一条实时活动，直到卡片成为消息

    subagent/progress 事件投影成每个子 agent 一条 kind=subagent 的运行中活动，并带上卡片；新进度把它移到末尾，较新的活动不会把仍在运行的卡片挤出显示窗口；结果卡片成为消息时，这条活动以 completed 结束且不再带卡片。

    :importance: P1
    :design: decision_b1ab45c4b3ec
    :design-point:
    """
    start_execution()
    emit_activity(_subagent("subagent/progress", "running", 0, at=1))
    emit_activity(_subagent("subagent/progress", "running", 1, at=2))
    reader = projection.ExecutionActivityProjection(EXECUTION_ID, runtime_limit=3)
    first = reader.read()
    live, = first["runtime_details"]
    assert (live["kind"], live["status"], live["content"]) == ("subagent", "running", "Survey")
    assert live["subagent"]["steps"] == [{"kind": "tool", "tool_name": "Bash", "text": "step 0", "error": False}]
    reader.acknowledge()
    # Newer activity does not push the running card out of view.
    for i in range(5):
        emit_activity(_record(i, kind="tool"))
    emit_activity(_subagent("subagent/progress", "running", 2, at=3))
    for i in range(5, 10):
        emit_activity(_record(i, kind="tool"))
    details = reader.read()["runtime_details"]
    assert [detail["kind"] for detail in details] == ["subagent", "tool", "tool", "tool"]
    assert len(details[0]["subagent"]["steps"]) == 2
    reader.acknowledge()
    # The finished card is a message; the run's activity ends with it.
    emit_activity(_subagent("item/completed", "completed", 2, end_id="r1", at=4))
    second = reader.read()
    assert [output["content_parts"][0]["type"] for output in second["outputs"]] == ["subagent_run"]
    ended = [detail for detail in second["runtime_details"] if detail["kind"] == "subagent"]
    assert [(detail["status"], "subagent" in detail) for detail in ended] == [("completed", False)]
    # A reader that starts over sees the same.
    fresh = projection.execution_projection_from_execution(EXECUTION_ID, runtime_limit=3)
    assert [(detail["kind"], detail["status"]) for detail in fresh["runtime_details"] if detail["kind"] == "subagent"] == [("subagent", "completed")]


def test_projection_only_changes_affected_cards():
    """A running plan stays pinned, retries do not rewrite it and completion evicts it."""
    from management_portal.execution.scheduler.activity import store_activity

    start_execution()
    plan = {"id": "runtime-update:plan", "kind": "plan", "status": "running", "native_plan": {}}

    def put(*cards):
        with portal_database(schema="execution_runtime").connect() as connection:
            changed = store_activity(connection, dict(execution_id=EXECUTION_ID, outputs=[], runtime_details=cards))
            connection.commit()
            return changed

    def versions():
        with portal_database(schema="execution_runtime").connect() as connection:
            rows = connection.execute(
                "SELECT detail->>'id' AS id, xmin::text AS version FROM execution_activity_cards "
                "WHERE execution_id=%s ORDER BY position", (EXECUTION_ID,),
            ).fetchall()
        return {row["id"]: row["version"] for row in rows}

    assert put(plan)
    initial = versions()
    assert not put(plan)
    assert put(*[_record(i, kind="tool")["activity"] for i in range(20)])
    current = versions()
    assert list(current) == [plan["id"], *(f"activity-{i}" for i in range(6, 20))]
    assert current.pop(plan["id"]) == initial[plan["id"]]
    assert put({**plan, "status": "completed"})
    assert versions() == current
