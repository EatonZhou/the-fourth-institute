"""Explicit account selection must not spend target quota to save a choice.

:module: platform.core
"""
import pytest

from management_portal.society_service.resident import backend as resident_backend, restart_domain as resident_restart_domain
from management_portal.society_service.domain_ports import execution_port
from tests.support.session_restart_test_support import _restart_domain


@pytest.mark.parametrize('strategy', ['compact', 'visible'])
def test_manual_handoff_selects_target_without_model_or_quota(monkeypatch, strategy):
    record, operations, saved = _restart_domain(monkeypatch)
    detached = []
    monkeypatch.setattr(resident_backend, 'delete_session_identity', lambda *a, **kw: detached.append(kw))
    monkeypatch.setattr(execution_port, 'health', lambda: pytest.fail('Selection must not inspect target quota'))
    with pytest.raises(ValueError, match="preserve"):
        resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
            'target_account': 'one', 'context_strategy': strategy,
        })
    assert not operations and not detached and not saved


def test_manual_handoff_save_failure_restores_previous_binding(monkeypatch):
    from management_portal.society_service.resident import record_domain as resident_record_domain
    record, operations, _ = _restart_domain(monkeypatch)
    restored = []
    monkeypatch.setattr(resident_backend, 'delete_session_identity', lambda *a, **kw: None)
    monkeypatch.setattr(resident_backend, 'restore_replaced_session', lambda *a: restored.append(a))
    def fail_save(*a, **kw):
        raise RuntimeError('configuration save failed')
    monkeypatch.setattr(resident_record_domain, 'save_resident_record', fail_save)
    with pytest.raises(RuntimeError, match='configuration save failed'):
        resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
            'target_account': 'one', 'context_strategy': 'preserve',
        })
    assert len(restored) == 1 and not operations
    assert restored[0][1]['previous_binding']['backend_session_id'] == 'session_old'
    assert record.get('backend_route_id', 'zero') == 'zero'
    assert not record.get('session_restart')


def test_manual_native_preparation_bypasses_quota_only_for_candidate(monkeypatch):
    record, operations, _ = _restart_domain(monkeypatch)
    result = resident_restart_domain.restart_resident_session(record['resident_id'], 'alice', {
        'target_account': 'one', 'context_strategy': 'preserve',
    })
    assert result['status'] == 'completed' and result['configuration_only']
    assert result['context_result'] == 'pending_first_input'
    assert record['backend_route_id'] == 'one'
    assert record['session_state'] == 'pending_create'
    assert not operations and not result['model_operation']
    assert not record.get('quota_reserve_override')


@pytest.mark.parametrize("body", [
    {}, {"operation": "switch_account", "target_provider": "codex"},
    {"operation": "switch_account", "account_selection": "fixed"},
])
def test_unassigned_restart_requires_a_choice_before_resolving_accounts(monkeypatch, body):
    from management_portal.execution.accounts.types import AccountChoiceRequired
    from management_portal.society_service.resident.quota_account_routes import _resident_quota_account_resolver

    record, operations, saved = _restart_domain(monkeypatch, source_route="", with_history=False)
    monkeypatch.setattr(resident_backend, "session_record", lambda *_args, **_kwargs: {})
    accounts = [{"account_id": "codex_one", "provider": "codex", "backend_route_id": "one"}]
    assert _resident_quota_account_resolver(accounts)(record, {}) == ""
    with pytest.raises(AccountChoiceRequired):
        resident_backend.execution_account(record, {})
    with pytest.raises(AccountChoiceRequired):
        resident_restart_domain.restart_resident_session(record["resident_id"], "alice", body)
    assert not operations and not saved


def test_restart_inherits_the_native_empty_service_route(monkeypatch):
    from management_portal.execution.accounts import selection

    monkeypatch.setattr(selection, "select", lambda *_a, **_kw: pytest.fail("bound service must not reselect"))
    source = resident_restart_domain._session_restart_source(
        {"backend": "kimi", "backend_route_id": "other"},
        {"provider": "kimi", "backend_session_id": "native", "backend_route_id": ""},
    )
    target = resident_restart_domain._restart_target({}, source, "kimi", "kimi")
    assert target.same_route and target.route == ""


def test_new_resident_and_explicit_auto_switch_select_for_requested_model_and_effort(monkeypatch):
    from management_portal.execution.accounts import registrations, selection
    from management_portal.society_service.resident import registration_domain
    from tests.support.account_selection_test_support import account

    rows = sorted((row for row in registrations.registrations("codex")
                   if row["kind"] == "subscription_login"), key=lambda row: row["account_id"])
    first, second = rows[:2]
    samples = [dict(account(row["account_id"]), backend_route_id=row["route_id"]) for row in (first, second)]
    samples[0]["selection_catalog"]["efforts_by_model"]["model"] = ["low"]
    monkeypatch.setattr(selection, "observations", lambda: samples)
    settings = {"account_selection": "auto", "model": "model", "reasoning_effort": "high"}
    target = resident_restart_domain._restart_target(settings, {"account_id": ""}, "codex", "codex")
    assert target.route == second["route_id"]
    assert registration_domain._registration_route({"runtime_settings": settings}, "codex") == target.route
