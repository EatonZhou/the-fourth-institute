"""Shared test fixtures for execution activity incremental."""

from __future__ import annotations
import json


EXECUTION_ID = "execution-" + "a" * 24


def _record(index: int, *, kind: str = "update", phase: str = "commentary") -> bytes:
    return (json.dumps({
        "type": "runtime_activity",
        "created_at": "2026-09-07T09:00:00Z",
        "activity": {
            "id": f"activity-{index}", "execution_id": EXECUTION_ID,
            "kind": kind, "title": kind, "status": "completed",
            "content": f"message-{index}", "message_phase": phase,
        },
    }, ensure_ascii=False) + "\n").encode()
