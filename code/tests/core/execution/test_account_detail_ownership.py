"""Read-only account attribution must not require an execution default.

:design: decision_4dea0db1f45a


:module: platform.core
"""
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.execution.accounts.accounts import DefaultAccountUnavailable, default_execution_accounts
from management_portal.execution.accounts.registrations import registrations
from management_portal.execution.accounts import selection as account_selection
from management_portal.execution.service import ExecutionService, ExecutionServiceServer
from management_portal.society_service.resident import account_policy, backend, intake_domain as intake
from tests.support.account_registration_test_support import register_codex
from tests.support.resident_execution_test_support import resident_record  # noqa: F401


class RpcExecutionService(ExecutionService):
    # The Resident fixture stubs these on the base class. Exercise the actual
    # facade -> RPC -> account owner contract in these regression cases.
    resolve_account = ExecutionService.resolve_account
    accounts = ExecutionService.accounts


@pytest.fixture
def unassigned_site(resident_record, tmp_path, monkeypatch):
    registry = register_codex(monkeypatch, tmp_path, default="")
    # Automatic selection no longer needs a configured default. Registered
    # accounts with no usable login represent a genuinely unassigned site;
    # existing session bindings still belong to their original account.
    observed = account_selection.observations
    monkeypatch.setattr(account_selection, "observations", lambda: [
        {**row, "login_state": "logged_out"} for row in observed()
    ])
    accounts = default_execution_accounts(account_registry=registry)
    catalog = [{**asdict(a), "backend_route_id": a.route_id} for a in accounts.accounts()]
    server = object.__new__(ExecutionServiceServer)
    server.accounts = accounts
    server.quota_monitor = SimpleNamespace(snapshot=lambda: {"accounts": catalog})
    service = RpcExecutionService(client=SimpleNamespace(request=server.dispatch))
    monkeypatch.setattr(intake.execution_port, "service", lambda: service)
    return accounts, service, catalog


def test_account_details_exclude_unassigned_and_hidden_residents(unassigned_site, resident_record, monkeypatch):
    """Bound ownership survives unrelated Residents with no available account."""
    accounts, service, _ = unassigned_site
    before = registrations("codex")
    unassigned = {**resident_record, "resident_id": "resident_bbbbbbbbbbbb"}
    hidden = {**resident_record, "resident_id": "resident_cccccccccccc"}
    monkeypatch.setattr(intake.resident_lineage, "all", lambda: [resident_record, unassigned, hidden])
    monkeypatch.setattr(intake, "_resident_visible_to_actor", lambda record, actor:
                        actor == "viewer" and record["resident_id"] != hidden["resident_id"])
    summary = intake.get_account_resident_summary("codex_zero", "viewer")
    assert summary["total"] == 1
    assert summary["open_resident_ids"] == [resident_record["resident_id"]]
    assert summary["without_session"] == 0
    assert intake.get_account_resident_summary("codex_one", "viewer")["total"] == 0
    # Invisible Residents are never resolved, even when routing itself is broken.
    monkeypatch.setattr(service, "resolve_account", Mock(side_effect=AssertionError("hidden route inspected")))
    assert intake.get_account_resident_summary("codex_zero", "visitor")["total"] == 0
    with pytest.raises(PermissionError):
        intake.get_account_resident_summary("codex_zero", "")
    assert registrations("codex") == before
    with pytest.raises(DefaultAccountUnavailable):
        accounts.resolve("codex")


def test_read_only_resolution_caches_unassigned_but_execution_stays_strict(unassigned_site, resident_record, monkeypatch):
    accounts, service, catalog = unassigned_site
    resolve = Mock(wraps=service.resolve_account)
    monkeypatch.setattr(service, "resolve_account", resolve)
    account_for = intake._resident_quota_account_resolver(a for a in catalog if a["provider"] != "kimi")
    assert account_for(resident_record, {}) == ""
    assert account_for(dict(resident_record), {}) == ""
    resolve.assert_not_called()
    implicit = {**resident_record, "backend": "kimi", "backend_route_id": ""}
    assert account_for(implicit, {}) == ""
    assert account_for(dict(implicit), {}) == ""
    resolve.assert_called_once()
    assert resolve.call_args.kwargs["allow_unassigned"] is True
    assert service.resolve_account("codex", "zero", allow_unassigned=True)["account_id"] == "codex_zero"
    from management_portal.execution.accounts.accounts import DefaultAccountUnavailable
    with pytest.raises(DefaultAccountUnavailable, match="请重新选择"):
        service.resolve_account("codex")
    with pytest.raises(ValueError, match="unknown Codex account route"):
        service.resolve_account("codex", "missing", allow_unassigned=True)
    assert accounts.resident_selection("codex")["default_account_id"] == ""


def test_account_details_include_only_configured_automatic_selection(unassigned_site, resident_record, monkeypatch):
    """A usable subscription does not assign a Resident without a required route."""
    _, _, catalog = unassigned_site
    monkeypatch.setattr(account_selection, "observations", lambda: [
        {**row, "kind": "subscription_login", "login_state": "logged_in"}
        for row in catalog if row["account_id"] == "codex_one"
    ])
    automatic = {**resident_record, "resident_id": "resident_bbbbbbbbbbbb", "backend_route_id": "one",
                 "execution_settings": {"account_selection": "auto"}}
    hidden = {**automatic, "resident_id": "resident_cccccccccccc"}
    unassigned = {**automatic, "resident_id": "resident_dddddddddddd", "backend_route_id": ""}
    monkeypatch.setattr(intake.resident_lineage, "all", lambda: [resident_record, automatic, hidden, unassigned])
    monkeypatch.setattr(intake, "_resident_visible_to_actor", lambda record, actor:
                        actor == "viewer" and record["resident_id"] != hidden["resident_id"])
    summary = intake.get_account_resident_summary("codex_one", "viewer")
    assert summary["total"] == 1
    # No intake snapshot exists for the synthetic unbound Resident. It is
    # counted for ownership, but must not become a bulk SetIntakeOpen target.
    assert summary["open_resident_ids"] == []
    assert summary["intake"] == {"open": 0, "closed": 0, "unknown": 1}
    assert summary["without_session"] == 1
    assert intake.get_account_resident_summary("codex_zero", "viewer")["open_resident_ids"] == [resident_record["resident_id"]]


@pytest.mark.parametrize("error", [ValueError("Multiple default Codex accounts"), RuntimeError("Execution unavailable")])
def test_read_only_resolution_preserves_real_errors(unassigned_site, monkeypatch, error):
    accounts, service, _ = unassigned_site
    monkeypatch.setattr(accounts, "resolve", Mock(side_effect=error))
    with pytest.raises(type(error), match=str(error)):
        service.resolve_account("codex", allow_unassigned=True)


def test_read_only_resolution_preserves_catalog_consistency_check(unassigned_site, resident_record, monkeypatch):
    _, service, catalog = unassigned_site
    monkeypatch.setattr(service, "resolve_account", Mock(return_value={
        "account_id": "kimi_missing", "backend_route_id": "missing",
    }))
    with pytest.raises(ValueError, match="absent from the account catalog"):
        account_for = intake._resident_quota_account_resolver(a for a in catalog if a["provider"] != "kimi")
        account_for({**resident_record, "backend": "kimi", "backend_route_id": ""}, {})


@pytest.mark.parametrize("provider, configured, binding, expected", [
    ("codex", "", {}, ""),
    ("codex", "one", {"backend_route_id": "two"}, "codex_two"),
    ("codex", "one", {"backend_route_id": "gone"}, ""),
    ("codex", "one", {"backend_route_id": "", "provider_session_ref": "bound"}, ""),
    ("kimi", "", {}, "service"),
    ("kimi", "subscription", {"backend_session_id": "live", "backend_route_id": ""}, "service"),
    ("provider_api", "api", {}, "api"),
    ("provider_api", "codex_two", {}, "codex_two"),
    ("provider_api", "", {}, ""),
])
def test_family_and_quota_observe_the_same_account_without_selection(
    monkeypatch, provider, configured, binding, expected,
):
    catalog = [
        {"account_id": aid, "provider": name, "backend_route_id": route}
        for aid, name, route in [
            ("codex_one", "codex", "one"), ("codex_two", "codex", "two"),
            ("codex", "codex", "three"),
            ("service", "kimi", ""), ("other", "kimi", "subscription"), ("api", "api", ""),
        ]
    ]
    record = {"backend": provider, "backend_route_id": configured, "execution_settings": {"account_selection": "auto"}}
    monkeypatch.setattr(backend, "session_record", lambda _: binding)
    monkeypatch.setattr(backend, "execution_account", Mock(side_effect=AssertionError("selected a new account")))
    monkeypatch.setattr(intake.execution_port, "service", Mock(side_effect=AssertionError("read a default")))
    assert intake._resident_quota_account_resolver(catalog)(record, binding) == expected
    assert account_policy.resident_account(record, catalog).get("account_id", "") == expected


def test_removed_empty_service_route_never_becomes_an_unbound_subscription(monkeypatch):
    catalog = [{"account_id": "other", "provider": "kimi", "backend_route_id": "subscription"}]
    binding = {"backend_session_id": "live", "provider": "kimi", "backend_route_id": ""}
    record = {"backend": "kimi", "backend_route_id": ""}
    monkeypatch.setattr(backend, "session_record", lambda _: binding)
    monkeypatch.setattr(intake.execution_port, "service", Mock(side_effect=AssertionError("read a default")))
    assert not intake._resident_quota_account_resolver(catalog)(record, binding)
    assert account_policy.resident_account(record, catalog) == {}
