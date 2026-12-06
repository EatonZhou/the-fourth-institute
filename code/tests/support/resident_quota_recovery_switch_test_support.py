"""Shared fixtures for a Provider usage rejection that returned its input to the queue."""

from types import SimpleNamespace
import pytest
from management_portal.society_service import background_tasks as tasks, lifecycle
from management_portal.society_service.domain_ports import execution_port
from management_portal.society_service.resident import (backend as resident_backend, execution_work as work, protocol,
                                                        quota_rejection, record_domain as records, restart_domain as restart)
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.resident_queue_reorder_test_support import _queue
from tests.support.resident_work_recovery_test_support import _account


def _record(resident_id):
    return records.find_resident(resident_id)


@pytest.fixture
def rejected(team, monkeypatch):
    """The used-up account ``one`` rejected the running input; ``two`` still has quota."""
    monkeypatch.setattr(lifecycle, "notify_execution_binding", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle, "wake_execution_binding", lambda *a, **k: None)
    rid = team.target["resident_id"]
    protocol.change_resident_state(rid, ACTOR, state_domain="intake", transition="open")
    record = _record(rid)
    record.update(backend_route_id="one", execution_settings={
        **record["execution_settings"], "account_selection": "auto", "auto_switch_on_quota": True})
    records.save_resident_record(record, commit_configuration=True)
    _, entries = _queue(team, 2)
    monkeypatch.setattr(resident_backend, "session_record", lambda _r: {})
    with records.state_lock(rid):
        record = _record(rid)
        job = work.read(record)
        assert quota_rejection.defer(record, job, "2026-12-05T12:10:00Z")
    with get_lineage_data_store().database.read() as c:
        task = tasks.store.read_task(c, tasks.QUOTA_REJECTION, job["execution_id"])
    accounts = [_account("codex", "one", 0, used_up=True, automatic_paused=True),
                _account("codex", "two", 80)]
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    calls = []
    monkeypatch.setattr(restart, "restart_resident_session",
                        lambda *a, **kw: calls.append((a, kw)) or {"status": "accepted"})
    return SimpleNamespace(rid=rid, mid=entries[0]["user_message_id"], task=task, accounts=accounts, calls=calls)


def recover(f):
    return quota_rejection.recover(f.task["task_id"], f.task["payload"])
