"""A waiter sees shared activity even without a local event.

:module: resident.conversation
"""
from __future__ import annotations

from unittest import mock

from management_portal.execution.service import ExecutionService

EXECUTION_ID = "execution-" + "a" * 24


def _running():
    return {"execution_id": EXECUTION_ID, "status": "running",
            "scheduler": {"updated_at": "2026-10-02T10:45:46.566Z"}, "events": [], "result": {}}


def test_shared_activity_revision_is_projected_without_local_events():
    """跨进程活动更新执行时间，等待器无需本地事件即可看到变化。"""
    calls = []

    def request(method, payload, timeout=None):
        calls.append(method)
        state = _running()
        if len(calls) >= 3:
            state["scheduler"]["updated_at"] = "2026-10-02T10:45:47.000Z"
        if len(calls) == 5:
            return {**state, "status": "completed", "events": [{"sequence": 1, "type": "completed"}],
                    "result": {"execution_id": EXECUTION_ID, "status": "completed", "output": {"message": "done"}}}
        return state

    client = mock.Mock()
    client.request.side_effect = request
    projected = []

    ExecutionService(client=client).wait(
        EXECUTION_ID, actor="sample_admin",
        on_snapshot=lambda snapshot: projected.append((snapshot["status"], snapshot["scheduler"]["updated_at"])),
    )

    assert projected == [
        ("running", "2026-10-02T10:45:46.566Z"),
        ("running", "2026-10-02T10:45:47.000Z"),
        ("completed", "2026-10-02T10:45:47.000Z"),
    ]
