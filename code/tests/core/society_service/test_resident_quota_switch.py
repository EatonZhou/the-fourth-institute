"""Explicit quota-switch intent shares Scheduler eligibility and restart handoff.

:module: resident.session
:importance: P1
:aspects: functional, behavior
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.accounts import registrations as account_registrations
from management_portal.society_service.family import quota as quota; from management_portal.society_service.resident import account_policy as policy, backend as resident_backend, execution_work as work, input_queue_domain as intake, record_domain as records, restart_domain as restart, conversation_stream as conversation
from management_portal.society_service.domain_ports import execution_port
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.family_quota_test_support import _account


@pytest.fixture
def switching(team, monkeypatch):
    record = dict(team.source)
    record.update(backend="codex", backend_route_id="one", family={},
                  execution_settings={"account_selection": "auto", "auto_switch_on_quota": True})
    intake.commit_resident_intake_state(record, "open")
    monkeypatch.setattr(records, "find_resident", lambda _: record)
    monkeypatch.setattr(resident_backend, "session_record", lambda _: {"backend_route_id": "one", "backend_session_id": "original"})
    accounts = [_account("one", 0), _account("two", 80)]
    accounts[0]["quota_reserve"].update(used_up=True, automatic_paused=True)
    gate = {"state": "closed", "reason": "quota_used_up", "account_id": "codex_one"}
    order = ["codex:subscription_login"]
    calls = []
    monkeypatch.setattr(account_registrations, "resolve_role", lambda name: ({"account_selection": "auto", "backend_priority": order}, False))
    service = SimpleNamespace(accounts=lambda: {"accounts": accounts},
        binding_quota_states=lambda bindings: {"resident:" + record["resident_id"]: dict(gate)})
    monkeypatch.setattr(execution_port, "service", lambda: service)
    monkeypatch.setattr(restart, "restart_resident_session", lambda *args, **kwargs: calls.append(args[2]))
    return SimpleNamespace(record=record, accounts=accounts, gate=gate, order=order, calls=calls, service=service)


def test_resident_controls_are_independent_from_site_order(switching, monkeypatch):
    f = switching
    settings = f.record["execution_settings"]
    settings["backend_role"] = "special"
    monkeypatch.setattr(account_registrations, "resolve_role", lambda *_: pytest.fail("Unexpected site lookup"))
    assert quota.auto_migration_enabled(f.record)
    assert quota.auto_migration_priority(f.record) == []
    settings.update(auto_switch_on_quota=False, emergency_switch_order=["claude:subscription_login"])
    assert not quota.auto_migration_enabled(f.record)
    settings["emergency_switch_on_quota"] = True
    assert quota.auto_migration_priority(f.record) == ["claude:subscription_login"]


@pytest.mark.parametrize("gate", [{}, {"state": "unknown", "reason": "quota_unknown"},
    {"state": "closed", "reason": "manual"}, {"state": "closed", "reason": "account_disabled"},
    {"state": "closed", "reason": "quota_recovery_unconfirmed"}, {"state": "open", "reason": ""}])
def test_projection_never_requests_manual_choice_without_confirmed_quota(switching, monkeypatch, gate):
    f = switching
    f.record["execution_settings"]["auto_switch_on_quota"] = False
    monkeypatch.setattr(execution_port, "service", lambda: pytest.fail("read projection must not call Execution"))
    projected = quota.quota_switch_state(f.record, execution_gate=gate)
    assert projected["auto_switch_on_quota"] is False
    assert projected["reason"] != "auto_switch_disabled"
    assert projected["state"] != "manual_required"


@pytest.mark.parametrize("gate, expected", [
    ({"state": "open"}, "ready"),
    ({"state": "closed", "reason": "quota_used_up"}, "manual_required"),
])
def test_legacy_failed_switch_receipt_only_applies_to_a_closed_gate(switching, gate, expected):
    f = switching
    rid = f.record["resident_id"]
    with quota.get_lineage_data_store().family_quota_migrations.transaction(f.record["lineage_id"], rid) as migration:
        migration.update(source_account="codex_one", switch_reason="migration_failed", status="unavailable")
    observed = quota.quota_switch_state(f.record, execution_gate={"account_id": "codex_one", **gate})
    assert observed["state"] == expected
    assert not f.calls


def test_different_model_or_unconfirmed_support_yields_to_user_order(switching):
    f = switching
    other = _account("three", 50, provider="claude")
    accounts = [*f.accounts, other]
    priority = ["claude:subscription_login", "codex:subscription_login"]
    for catalog in ({"fresh": False, "models": ["default"]},
                    {"fresh": True, "models": ["other"], "default_model": "other"}):
        f.accounts[1]["selection_catalog"] = catalog
        assert policy.fallback_account(accounts, "codex", "one", [], priority=priority) == other
        assert policy.fallback_account(accounts, "codex", "one", [], priority=[]) == {}


@pytest.mark.parametrize("remaining,active,winner", [
    ([21, 99], [0, 1], "peer0"), ([20, 21], [0, 1], "peer1"),
    ([19, 20], [0, 1], "peer1"), ([0, 0], [0, 0], None),
    ([80, 4], [2, 0], "peer1"), ([20, 0], [2, 0], None), ([90, 99], [2, 2], None),
])
def test_quota_and_free_capacity(remaining, active, winner):
    """有空位且额度高于 20% 时按负载选，否则选剩余额度最高的正值。"""
    accounts = [_account("source", 0)]
    for index, (quota_left, busy) in enumerate(zip(remaining, active)):
        peer = _account(f"peer{index}", quota_left)
        peer.update(max_concurrency=2, active_count=busy)
        accounts.append(peer)
    selected = policy.fallback_account(accounts, "codex", "source", [])
    assert selected.get("backend_route_id") == winner
