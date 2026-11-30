"""Observed quotas change the intake switch independently of work or Operator reads."""
from types import SimpleNamespace
import time

import pytest

from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service import resident_quota_intake as observer
from management_portal.society_service.resident import management_domain as management
from tests.support.conversation_account_resolution_batch_test_support import catalog, populate


def observation():
    return {"account_id": "codex_one", "provider": "codex", "backend_route_id": "one", "status": "ok",
            "quota_reserve": {"fresh": True, "complete": True, "remaining": 1, "status": "reserved",
                              "observed_at": time.time(), "max_age_seconds": 30,
                              "close_threshold": {"value": 2, "supported": True}}}


@pytest.mark.parametrize("changes,expected", [
    ({"remaining": 2}, "open"), ({"remaining": 0.5}, "closed"), ({"remaining": None}, "open"),
    ({"status": "unknown"}, "open"), ({"complete": False}, "open"), ({"fresh": False}, "open"),
    ({"valid_until": 1}, "open"), ({"observed_at": 1}, "open"), ({"credits_active": True}, "open"),
    ({"close_threshold": {"value": 0, "supported": True}}, "open"),
])
def test_threshold_evidence(changes, expected):
    account = observation()
    account["quota_reserve"].update(changes)
    assert observer._observed_intake(account, time.time()) == expected


def test_observe_close_manual_takeover_and_recovery(catalog, monkeypatch):
    first, second, released, other = populate(4, routes=[("codex", "one")] * 3 + [("codex", "two")])
    accounts = [observation(), {**observation(), "account_id": "codex_two", "backend_route_id": "two",
                               "quota_reserve": {}}]
    service = SimpleNamespace(accounts=lambda: {"accounts": accounts})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    wake = []
    monkeypatch.setattr(observer, "wake_execution_binding", wake.append)
    get = resident_catalog.get_catalog().get

    management._commit_manual_resident_intake_state(get(released), "open", allow_quota_override=True)
    observer.reconcile_quota_intake()
    assert get(first)["intake_open"] is False and get(second)["intake_open"] is False
    token = get(first)["intake_transition_id"]
    assert token.startswith("quota:")
    assert get(other)["intake_open"] and get(released)["intake_open"]
    observer.reconcile_quota_intake()
    assert get(first)["intake_transition_id"] == token
    management._commit_manual_resident_intake_state(get(second), "closed", allow_quota_override=True)
    accounts[0]["quota_reserve"].update(status="available", remaining=70)
    observer.reconcile_quota_intake()
    assert get(first)["intake_open"]
    assert get(second)["intake_open"] is False
    assert wake == [first]


@pytest.mark.parametrize("quota_changes", [{"fresh": False}, {"status": "unknown"}, {}, {"credits_active": True}])
def test_only_owned_close_recovers_when_low_reading_no_longer_applies(catalog, monkeypatch, quota_changes):
    automatic, manual = populate(2, routes=[("codex", "one")])
    account = observation()
    service = SimpleNamespace(accounts=lambda: {"accounts": [account]})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    get = resident_catalog.get_catalog().get
    management._commit_manual_resident_intake_state(get(manual), "closed", allow_quota_override=True)
    observer.reconcile_quota_intake()
    assert not get(automatic)["intake_open"]
    if quota_changes:
        account["quota_reserve"].update(quota_changes)
    else:
        account["quota_reserve"] = {}  # Collection disabled.
    observer.reconcile_quota_intake()
    assert get(automatic)["intake_open"] and not get(manual)["intake_open"]


def test_scoped_credits_release_recovers_only_its_closed_resident(catalog, monkeypatch):
    allowed, other = populate(2, routes=[("codex", "one")])
    account = observation()
    service = SimpleNamespace(accounts=lambda: {"accounts": [account]})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    get = resident_catalog.get_catalog().get
    observer.reconcile_quota_intake()
    assert not get(allowed)["intake_open"] and not get(other)["intake_open"]
    monkeypatch.setattr(observer.resident_session_credits, "override_enabled", lambda record: record["resident_id"] == allowed)
    observer.reconcile_quota_intake()
    assert get(allowed)["intake_open"] and not get(other)["intake_open"]


def test_low_account_pages_skip_unrelated_open_residents_and_find_new_bindings(catalog, monkeypatch):
    from tests.support.agent_data_test_support import register_session

    account = observation()
    accounts = [account, {**account, "account_id": "codex_two", "backend_route_id": "two", "quota_reserve": {}}]
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    first, unrelated, rebound, fourth, last = populate(5, routes=[
        ("codex", "one"), ("codex", "two"), ("codex", "two"), ("codex", "one"), ("codex", "one")])
    catalog_owner = resident_catalog.get_catalog()
    read = catalog_owner.get_identity_records
    pages = []

    def lookup(ids):
        pages.append(list(ids))
        return read(ids)

    monkeypatch.setattr(catalog_owner, "get_identity_records", lookup)
    monkeypatch.setattr(observer, "PAGE_SIZE", 2)
    tick = observer.QuotaIntakeObserver()
    tick()
    assert pages == [[first, fourth]]
    register_session(catalog_owner.get(rebound), "later-session", backend_route_id="one")
    tick()
    assert pages[-1] == [last]
    tick()
    assert pages[-1] == [first, rebound]
    assert not catalog_owner.get(rebound)["intake_open"]
    assert catalog_owner.get(unrelated)["intake_open"]
    assert all(len(page) <= 2 and unrelated not in page for page in pages)


@pytest.mark.parametrize("unreachable", [False, True])
def test_missing_collection_row_releases_owned_close_only(catalog, monkeypatch, unreachable):
    automatic, manual = populate(2, routes=[("codex", "one")])
    accounts = [observation()]
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    get = resident_catalog.get_catalog().get
    management._commit_manual_resident_intake_state(get(manual), "closed", allow_quota_override=True)
    observer.reconcile_quota_intake()
    assert not get(automatic)["intake_open"]
    accounts.clear()
    if unreachable:
        def offline():
            raise observer.ExecutionServiceUnavailable("account monitor unavailable")
        monkeypatch.setattr(observer.execution_port, "service", offline)
    observer.reconcile_quota_intake()
    assert get(automatic)["intake_open"] and not get(manual)["intake_open"]


def test_new_resident_is_closed_without_a_change_in_account_reading(catalog, monkeypatch):
    routes = [("codex", "one")]
    account = observation()
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": [account]}))
    first = populate(1, routes=routes)[0]
    tick = observer.QuotaIntakeObserver()
    tick()
    get = resident_catalog.get_catalog().get
    assert not get(first)["intake_open"]
    added = populate(2, routes=routes)[1]
    assert get(added)["intake_open"]
    tick()
    assert not get(added)["intake_open"]
