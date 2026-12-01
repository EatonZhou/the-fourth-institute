"""Explicit quota-switch intent shares Scheduler eligibility and restart handoff.

:module: resident.session
:importance: P1
:aspects: functional, behavior
"""
from types import SimpleNamespace

import pytest

from management_portal.execution.accounts import registrations as account_registrations
from management_portal.society_service.family import role_intake as quota; from management_portal.society_service.resident import account_policy as policy, backend as resident_backend, execution_work as work, input_queue_domain as intake, record_domain as records, restart_domain as restart, conversation_stream as conversation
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
    assert not quota.auto_migration_enabled(f.record)
    assert quota.auto_migration_priority(f.record) == []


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


def test_different_model_or_unconfirmed_support_yields_to_user_order(switching):
    f = switching
    other = _account("three", 50, provider="claude")
    accounts = [*f.accounts, other]
    priority = ["claude:subscription_login", "codex:subscription_login"]
    for catalog in ({"fresh": False, "models": ["default"]},
                    {"fresh": True, "models": ["other"], "default_model": "other"}):
        f.accounts[1]["selection_catalog"] = catalog
        assert policy.fallback_account(accounts, "codex", "one", [], priority=[{"kind": k, "model": "default"} for k in priority]) == dict(other, migration_model="default")
        assert policy.fallback_account(accounts, "codex", "one", [], priority=[]) == {}


@pytest.mark.parametrize("remaining,active,winner", [
    ([21, 99], [0, 1], "peer0"), ([20, 21], [0, 1], "peer0"),
    ([15, 16], [0, 1], "peer1"), ([0, 0], [0, 0], None),
    ([80, 4], [2, 0], None), ([20, 0], [2, 0], None), ([90, 99], [2, 2], None),
])
def test_quota_and_free_capacity(remaining, active, winner):
    """仅从有空位且余额严格高于阈值的账号中按优先顺序选择。"""
    accounts = [_account("source", 0)]
    for index, (quota_left, busy) in enumerate(zip(remaining, active)):
        peer = _account(f"peer{index}", quota_left)
        peer.update(max_concurrency=2, active_count=busy)
        accounts.append(peer)
    selected = policy.fallback_account(accounts, "codex", "source", [])
    assert selected.get("backend_route_id") == winner


def test_preference_applies_after_strict_threshold_and_before_balance_or_load():
    accounts = [_account("source", 0), _account("first", 15), _account("second", 16),
                _account("rich", 95)]
    accounts[2].update(active_count=1, max_concurrency=2)
    order = ["codex_first", "codex_second"]
    def pick(threshold, tried=()):
        return policy.fallback_account(accounts, "codex", "source", tried, threshold=threshold,
                                       account_order=order).get("backend_route_id")
    assert pick(15) == "second"
    assert pick(16) == "rich"
    assert pick(15, ["codex_second"]) == "rich"
    assert pick(95) is None


def test_cross_provider_uses_only_selected_model():
    source = _account("source", 3)
    target = _account("peer", 90, provider="claude")
    target["selection_catalog"]["models"].append("explicit")
    for model in ("", "removed", "explicit"):
        chosen = policy.fallback_account([source, target], "codex", "source", [],
            priority=[{"kind": "claude:subscription_login", "model": model}])
        if model == "explicit":
            options = policy.migration_target_options(chosen, "codex", source_settings={"model": "default"})
            assert options["model"] == "explicit"
        else:
            assert chosen == {}


def test_catalog_order_without_saved_preferences_and_after_discovery():
    source = _account("source", 0)
    peer = _account("peer", 80, provider="claude")
    models = peer["selection_catalog"]["models"] = ["z", "b"]
    def pick(rows):
        return policy.fallback_account([source, peer], "codex", "source", [],
            include_discovered=True, priority=rows).get("migration_model")
    assert pick([]) == "b"
    kind = "claude:subscription_login"
    saved = [{"kind": kind, "model": "z"}, {"kind": kind, "model": "b", "enabled": False}]
    models.append("a")
    assert pick(saved) == "z"
    models.remove("z")
    assert pick(saved) == "a"
    peer["selection_catalog"]["fresh"] = False
    assert pick(saved) is None


def test_subscription_model_defaults():
    from management_portal.execution.accounts.migration_types import default_model_order

    codex = "codex:subscription_login"
    claude = "claude:subscription_login"
    pairs = [(codex, "gpt-" + name) for name in (
        "5.6-sol", "6-luna", "6-terra", "6-astra", "6-sol", "6.10-astra", "6.2-sol")]
    pairs += [(claude, "claude-" + tier + "-5-5") for tier in ("haiku", "sonnet", "fable", "opus")]
    rows = default_model_order(pairs, "codex")
    assert [row["model"] for row in rows if row["enabled"]] == [
        "gpt-6.10-astra", "gpt-6.2-sol", "gpt-6-sol", "gpt-6-astra",
        "claude-opus-5-5", "claude-fable-5-5", "claude-sonnet-5-5"]
    assert default_model_order(pairs, "claude")[0]["model"] == "claude-opus-5-5"
