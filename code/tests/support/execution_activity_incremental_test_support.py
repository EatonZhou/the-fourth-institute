"""Shared test fixtures for execution activity incremental."""

from __future__ import annotations
from management_common.portal.database import portal_database
from management_portal.execution.event_projection import project_events
from management_portal.execution.scheduler.activity import store_activity


EXECUTION_ID = "execution-" + "a" * 24


def _record(index: int, *, kind: str = "update", phase: str = "commentary") -> dict:
    return {
        "type": "runtime_activity",
        "created_at": "2026-09-07T09:00:00Z",
        "activity": {
            "id": f"activity-{index}", "execution_id": EXECUTION_ID,
            "kind": kind, "title": kind, "status": "completed",
            "content": f"message-{index}", "message_phase": phase,
        },
    }


def start_execution(execution_id=EXECUTION_ID):
    with portal_database(schema="execution_runtime").connect() as connection:
        connection.execute("""
            INSERT INTO executions(execution_id, capability, actor, priority, correlation_id,
                                   request_json, status, created_at, updated_at)
            VALUES (%s, 'test', 'CASE-A', 0, '', '{}', 'running', now(), now())
        """, (execution_id,))
        connection.commit()


def emit_activity(event, execution_id=EXECUTION_ID):
    with portal_database(schema="execution_runtime").connect() as connection:
        changed = store_activity(connection, project_events([{**event, "execution_id": execution_id}], execution_id))
        connection.commit()
        return changed
