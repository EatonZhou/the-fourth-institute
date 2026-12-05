"""Shared test fixtures for resident lifecycle operations."""

from __future__ import annotations
import pytest
from management_portal.society_service import invariant_locks
from management_portal.society_service.resident.lifecycle import ResidentLifecycleOperations
from management_portal.society_service.state_store import LineageDataStore


@pytest.fixture
def operations(tmp_path, monkeypatch):
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path)
    return ResidentLifecycleOperations(LineageDataStore())


def task_relation():
    from management_portal.society_service.resident.lifecycle import table, TASK_KINDS
    return f"(SELECT task_id AS operation_id,subject AS resident_id,progress AS payload_json,last_error,state " \
           f"FROM {table()} WHERE kind IN {TASK_KINDS} AND state NOT IN ('succeeded','cancelled')) AS lifecycle"


def due_sql(one=True):
    from management_portal.society_service.resident.lifecycle import table, TASK_KINDS
    sql = f"UPDATE {table()} SET next_attempt_at=to_timestamp(0) WHERE kind IN {TASK_KINDS} AND state='queued'"
    return sql + " AND task_id=%s" if one else sql
