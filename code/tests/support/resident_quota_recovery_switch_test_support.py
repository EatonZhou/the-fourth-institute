"""Shared test fixtures for resident quota recovery switch."""

from types import SimpleNamespace
import pytest
from management_portal.execution.accounts import registrations as account_registrations
from management_portal.society_service.resident import record_domain as records, restart_domain as restart
from management_portal.society_service.domain_ports import execution_port
from tests.support.cross_owner_storage_test_support import owners
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.resident_mailbox_requeue_test_support import _record
from tests.support.resident_work_recovery_test_support import _failed, _account


@pytest.fixture
def exhausted(team, monkeypatch):
    rid, mid = _failed(team, monkeypatch, "You've hit your weekly limit")
    record = _record(rid)
    record.update(backend_route_id="one", execution_settings={
        **record["execution_settings"], "account_selection": "auto", "auto_switch_on_quota": True})
    records.save_resident_record(record, commit_configuration=True)
    accounts = [_account("codex", "one", 0, used_up=True, automatic_paused=True),
                _account("codex", "two", 80)]
    order = ["codex:subscription_login"]
    monkeypatch.setattr(account_registrations, "resolve_role", lambda _: ({"backend_priority": order}, False))
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    calls = []
    monkeypatch.setattr(restart, "restart_resident_session", lambda *a, **kw: calls.append(a[2]) or {"status": "accepted"})
    return SimpleNamespace(rid=rid, mid=mid, accounts=accounts, order=order, calls=calls)
