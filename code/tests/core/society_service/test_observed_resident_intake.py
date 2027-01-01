"""Observed quotas change the intake switch independently of work or Operator reads."""
from types import SimpleNamespace
import time

import pytest

from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service import resident_quota_intake as observer
from management_portal.society_service.resident import management_domain as management
from management_portal.society_service.resident.quota_observation import observed_intake
from tests.support.conversation_account_resolution_batch_test_support import catalog, populate


def observation():
    return {"account_id": "codex_one", "provider": "codex", "backend_route_id": "one", "status": "ok",
            "quota_reserve": {"fresh": True, "complete": True, "remaining": 1, "status": "reserved",
                              "observed_at": time.time(), "max_age_seconds": 30,
                              "close_threshold": {"value": 2, "supported": True}}}


@pytest.mark.parametrize("changes,expected", [
    ({"used_up": True, "remaining": 0, "close_threshold": {"value": 0}}, "closed"),
    ({"used_up": True, "credits_active": True}, "open"),
    ({"remaining": 2}, "open"), ({"remaining": 0.5}, "closed"), ({"remaining": None}, "open"),
    ({"status": "unknown"}, "open"), ({"complete": False}, "open"), ({"fresh": False}, "open"),
    ({"valid_until": 1}, "open"), ({"observed_at": 1}, "open"), ({"credits_active": True}, "open"),
    ({"close_threshold": {"value": 0, "supported": True}}, "open"),
])
def test_threshold_evidence(changes, expected):
    account = observation()
    account["quota_reserve"].update(changes)
    assert observed_intake(account, time.time()) == expected


def test_unbound_auto_intake_tracks_execution_account(catalog, monkeypatch):
    from management_portal.execution.accounts import selection
    from management_portal.society_service.resident import default_backend
    from tests.support.account_selection_test_support import account

    from management_portal.execution.accounts import backends
    backends.reconcile()
    rid, = populate(1, routes=[("codex", "one")])
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(rid)
    record.update(intake_open=False, intake_transition_id="quota:old",
                  execution_settings={"account_selection": "auto", "auto_switch_on_quota": True,
                                      "model": "model", "reasoning_effort": "high"})
    disabled = dict(record, execution_settings=dict(record["execution_settings"], auto_switch_on_quota=False))
    assert default_backend.configuration(disabled, {}) is None
    store.put_resident_record(rid, record, commit_intake=True, commit_configuration=True)
    one, two = [dict(account("codex_" + route, 0), backend_route_id=route) for route in ("one", "two")]
    for item in (one, two):
        item["quota_reserve"].update(status="reserved", complete=True, observed_at=time.time())
    two["quota_reserve"]["credits_active"] = True
    accounts = [one, two]
    monkeypatch.setattr(selection, "observations", lambda: accounts)
    assert default_backend.configuration(record, {})["backend_route_id"] == "two"
    monkeypatch.setattr(selection, "observations", lambda: pytest.fail("must reuse the observer snapshot"))
    monkeypatch.setattr(observer, "_accounts", lambda: accounts)
    wakes = []
    monkeypatch.setattr(observer, "wake_execution_binding", wakes.append)
    observer.reconcile_quota_intake()
    assert wakes == [rid]
    assert store.resident_record(rid)["intake_open"]
    assert store.resident_record(rid)["backend_route_id"] == "one"
    resolve = observer._resident_quota_account_resolver(accounts)
    assert resolve(record, {}) == "codex_two"
    assert resolve(record, {"backend_route_id": "one"}) == "codex_one"
    assert resolve({**record, "execution_settings": {"account_selection": "fixed"}}, {}) == "codex_one"

    # Only the selected route changes. Revisit this unbound Resident even
    # though its saved route has remained depleted throughout.
    previous = observer._facts(accounts, time.time())
    depleted = [one, {**two, "quota_reserve": {**two["quota_reserve"], "credits_active": False}}]
    observer._reconcile(depleted, observer._facts(depleted, time.time()), previous, set(), active=lambda: True)
    assert not store.resident_record(rid)["intake_open"]


def test_unassigned_resident_does_not_inherit_default_quota_or_migration(catalog, monkeypatch):
    new, automatic, manual, rejected, assigned = populate(5, routes=[("codex", "")] * 4 + [("codex", "one")])
    owner = resident_catalog.get_catalog()
    store = owner.state_store
    for rid, token in [(automatic, "quota:old"), (manual, "manual"), (rejected, "quota:rejected:old")]:
        record = store.resident_record(rid)
        record.update(intake_open=False, intake_transition_id=token)
        store.put_resident_record(rid, record, commit_intake=True)
    service = SimpleNamespace(accounts=lambda: {"accounts": [observation()]})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    wakes, rejections = [], []
    monkeypatch.setattr(observer, "wake_execution_binding", wakes.append)
    from management_portal.society_service.resident import quota_rejection
    monkeypatch.setattr(quota_rejection, "wake_on_observation", lambda _, r: rejections.append(r["resident_id"]))

    observer.reconcile_quota_intake()
    assert owner.get(new)["intake_open"]
    assert owner.get(automatic)["intake_open"]
    assert wakes == [automatic]
    assert owner.get(manual)["intake_open"] is False
    assert owner.get(rejected)["intake_transition_id"] == "quota:rejected:old"
    assert rejections == [rejected]
    assert owner.get(assigned)["intake_open"] is False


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
    assert not get(released)["intake_open"]  # opening before a Close gives no exemption
    management._commit_manual_resident_intake_state(get(released), "open", allow_quota_override=True)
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
    assert get(released)["intake_open"] and not get(released)["quota_reserve_override"]["enabled"]
    accounts[0]["quota_reserve"].update(status="reserved", remaining=1)
    observer.reconcile_quota_intake()
    assert not get(released)["intake_open"]


def test_manual_reopen_ends_on_recovery_even_between_observer_sweeps(catalog, monkeypatch):
    rid, = populate(1, routes=[("codex", "one")])
    get = resident_catalog.get_catalog().get
    account = observation()
    accounts = [account]
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    monkeypatch.setattr(observer, "wake_execution_binding", lambda _: None)

    def observe(previous):
        facts = observer._facts(accounts, time.time())
        return observer._reconcile(accounts, facts, previous, set(), active=lambda: True)

    before = observe(None)
    assert not get(rid)["intake_open"]
    management._commit_manual_resident_intake_state(get(rid), "open", allow_quota_override=True)
    assert get(rid)["quota_reserve_override"]["threshold_scope"]["account_id"] == "codex_one"
    observer.reconcile_quota_intake()
    assert get(rid)["intake_open"]
    account["quota_reserve"] = {**account["quota_reserve"], "remaining": 2}
    healthy = observe(before)
    assert not get(rid)["quota_reserve_override"]["enabled"]
    account["quota_reserve"] = {**account["quota_reserve"], "remaining": 1}
    observe(healthy)
    assert not get(rid)["intake_open"]


@pytest.mark.parametrize("case", ["legacy", "other_account", "expired", "used_up"])
def test_unrelated_releases_cannot_keep_intake_open(catalog, monkeypatch, case):
    rid, = populate(1, routes=[("codex", "one")])
    owner = resident_catalog.get_catalog()
    record = owner.get(rid)
    policy = {"binding_id": "resident:" + rid, "enabled": True, "revision": 1}
    if case != "legacy":
        policy["threshold_scope"] = {"account_id": "codex_two" if case == "other_account" else "codex_one",
                                     "valid_until": 1 if case == "expired" else None}
    record["quota_reserve_override"] = policy
    observer.resident_record_domain.save_resident_record(record, commit_configuration=True)
    account = observation()
    account["quota_reserve"]["used_up"] = case == "used_up"
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": [account]}))
    observer.reconcile_quota_intake()
    assert not owner.get(rid)["intake_open"]


def test_arrival_rechecks_threshold_without_waiting_for_observer(catalog, monkeypatch):
    automatic, manual = populate(2, routes=[("codex", "one")])
    account = observation()
    monkeypatch.setattr(observer.execution_port, "service",
                        lambda: SimpleNamespace(accounts=lambda: {"accounts": [account]}))
    wake = []
    monkeypatch.setattr(observer, "wake_execution_binding", wake.append)
    read = resident_catalog.get_catalog().get_admission
    observer.reconcile_quota_intake()
    observer.recheck_quota_closed_intake(read(automatic))
    assert not read(automatic)["intake_open"]
    stale = read(manual)
    management._commit_manual_resident_intake_state(resident_catalog.get_catalog().get(manual), "closed", allow_quota_override=True)
    account["quota_reserve"].update(status="available", remaining=96)
    account["quota_reserve"]["close_threshold"]["value"] = 0
    observer.recheck_quota_closed_intake(stale)
    observer.recheck_quota_closed_intake(read(manual))
    observer.recheck_quota_closed_intake(read(automatic))
    assert read(automatic)["intake_open"] and not read(manual)["intake_open"]
    assert wake == [automatic]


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
    after = observer.reconcile_quota_intake()
    assert pages == [[first, fourth]]
    register_session(catalog_owner.get(rebound), "later-session", backend_route_id="one")
    after = observer.reconcile_quota_intake(after)
    assert pages[-1] == [last]
    after = observer.reconcile_quota_intake(after)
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
    tick = observer.reconcile_quota_intake
    tick()
    get = resident_catalog.get_catalog().get
    assert not get(first)["intake_open"]
    added = populate(2, routes=routes)[1]
    assert get(added)["intake_open"]
    tick()
    assert not get(added)["intake_open"]


def test_steward_low_quota_episodes(catalog, monkeypatch):
    from tests.support.family_test_support import set_role

    member, steward, facade = populate(3, routes=[("codex", "one"), ("codex", "two"), ("codex", "two")])
    for rid, role in [(member, "member"), (steward, "steward"), (facade, "facade")]:
        set_role(rid, family_id="fbi_000000000001", role=role)
    owner = resident_catalog.get_catalog().state_store
    def configure(**changes):
        record = owner.resident_record(member)
        record["execution_settings"] = {**record.get("execution_settings", {}), **changes}
        owner.put_resident_record(member, record, commit_configuration=True)

    account = observation()
    account.update(kind="subscription_login", login_state="logged_in",
                   selection_catalog={"fresh": True, "default_model": "original", "models": ["original"]})
    peer = {**account, "account_id": "codex_two", "backend_route_id": "two",
            "quota_reserve": {"fresh": True, "remaining": 40, "status": "available"}}
    alternative = {**peer, "provider": "claude", "account_id": "claude_other", "backend_route_id": "other",
                   "selection_catalog": {"fresh": True, "default_model": "standard", "models": ["standard", "backup"]}}
    accounts = [account, peer, alternative]
    quota = account["quota_reserve"]
    quota.update(remaining=2.5, status="available")
    quota["close_threshold"]["metric"] = "percent"
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    sends = []
    def deliver(sender, target, ref, envelope):
        assert sender == {"facade": facade} and target == steward and ref == "low-quota-assessment"
        sends.append(envelope)
        if len(sends) == 1:
            raise TimeoutError("lost receipt")

    monkeypatch.setattr(observer.low_quota.maintenance, "send", deliver)
    configure(auto_switch_on_quota=False)
    delivered = set()
    def tick():
        from management_portal.society_service import background_tasks as tasks
        observer.reconcile_quota_intake()
        with owner.database.read() as c:
            rows = c.execute(f"SELECT task_id,payload FROM {tasks.table()} WHERE kind=%s ORDER BY created_at",
                             (tasks.LOW_QUOTA,)).fetchall()
        for row in rows:
            if row["task_id"] not in delivered:
                try:
                    observer.low_quota.deliver(row["task_id"], row["payload"])
                except TimeoutError:
                    continue
                delivered.add(row["task_id"])
    tick()
    assert not sends
    configure(auto_switch_on_quota=True)
    tick()
    assert not sends  # A configured but idle member needs no assessment.
    from management_portal.society_service.lineage.data_mailbox import sync_mailbox_queue
    owner.database.write(lambda c: sync_mailbox_queue(c, member, [{"user_message_id": "quota-work"}]))
    quota["remaining"] = 2.4
    tick()
    tick()
    assert len(sends) == 2 and sends[0] == sends[1]
    assert member in sends[0]["content_parts"][0]["text"] and owner.resident_record(member)["intake_open"]
    assert "codex_two，模型 original" in sends[0]["content_parts"][0]["text"]
    configure(emergency_switch_on_quota=True, quota_model_order=[{"kind": "claude:subscription_login", "model": "backup"}],
              quota_candidate_percent=40)
    alternative["quota_reserve"] = {**peer["quota_reserve"], "remaining": 41}
    quota.update(remaining=10, fresh=False)
    tick()
    quota.update(remaining=2.5, fresh=True)
    tick()
    assert len(sends) == 2
    quota["remaining"] = 3
    tick()
    quota["remaining"] = 2.9
    tick()
    assert len(sends) == 3 and sends[-1]["message_id"] != sends[0]["message_id"]
    assert "claude_other，模型 backup" in sends[-1]["content_parts"][0]["text"]
    configure(quota_alert_percent=1, emergency_switch_on_quota=False)
    tick()
    quota["remaining"] = 1
    tick()
    assert len(sends) == 3
    configure(auto_switch_on_quota=False)
    quota["remaining"] = 0.5
    tick()
    assert len(sends) == 3
    configure(auto_switch_on_quota=True)
    tick()
    assert len(sends) == 4 and "保留原绑定" in sends[-1]["content_parts"][0]["text"]


def test_closed_steward_quota_notice_waits_for_work(catalog):
    from management_portal.society_service import background_tasks as tasks
    from management_portal.society_service.lineage.data_mailbox import sync_mailbox_queue
    from tests.support.family_test_support import set_role

    steward, facade = populate(2, routes=[("codex", "one"), ("codex", "two")])
    family_id = "fbi_000000000001"
    for rid, role in [(steward, "steward"), (facade, "facade")]:
        set_role(rid, family_id=family_id, role=role)
    database = resident_catalog.get_catalog().state_store.database
    record = {"resident_id": steward, "family": {"family_id": family_id, "role": "steward"}}
    account = observation()
    account["quota_reserve"].update(remaining=0)
    account["quota_reserve"]["close_threshold"]["metric"] = "percent"

    def contacts():
        with database.read() as c:
            return c.execute(f"SELECT payload FROM {tasks.table()} WHERE kind=%s AND subject=%s",
                             (tasks.LOW_QUOTA, steward)).fetchall()

    observer.low_quota.observe(database, [(record, account, True)], [account])
    assert not contacts()
    database.write(lambda c: sync_mailbox_queue(c, steward, [{"user_message_id": "waiting"}]))
    observer.low_quota.observe(database, [(record, account, True)], [account])
    observer.low_quota.observe(database, [(record, account, True)], [account])
    (notice,) = contacts()
    assert notice["payload"]["contact"] is True


def test_close_switch_waits_for_work_and_eligible_peer(catalog, monkeypatch):
    from management_portal.execution.accounts import backends
    backends.reconcile()
    from management_portal.society_service.lineage.data_mailbox import sync_mailbox_queue
    from management_portal.society_service.resident import restart_domain
    from tests.support.family_quota_test_support import _account

    rid, = populate(1, routes=[("codex", "one")])
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(rid)
    record["execution_settings"] = {"auto_switch_on_quota": False, "switch_on_quota_close": False}
    store.put_resident_record(rid, record, commit_configuration=True)
    source = {**_account("one", 1), **observation()}
    peer = _account("two", 15)
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(
        accounts=lambda: {"accounts": [source, peer]}))
    calls = []
    monkeypatch.setattr(restart_domain, "restart_resident_session", lambda *args, **kwargs: calls.append((args, kwargs)))
    observer.reconcile_quota_intake()
    observer.reconcile_quota_intake()
    assert not calls
    store.database.write(lambda c: sync_mailbox_queue(c, rid, [{"user_message_id": "waiting"}]))
    observer.reconcile_quota_intake()
    assert not calls
    peer.update(_account("two", 80))
    observer.reconcile_quota_intake()
    assert not calls
    # Model the interval between the owner's commit and PostgreSQL notification
    # delivery. The automatic switch must observe that commit immediately.
    from management_common.state import notifications
    token = object()
    clock = SimpleNamespace(snapshot=lambda *keys: token, current=lambda value: value is token)
    monkeypatch.setattr(notifications, "generations", lambda *args: clock)
    resident_catalog.get_catalog().get_identity_records([rid])
    store.resident_record(rid)
    store.write_resident_execution_settings(rid, {"auto_switch_on_quota": True, "switch_on_quota_close": False})
    observer.reconcile_quota_intake(resident_ids=[rid])
    (args, kwargs), = calls
    assert args[2]["target_account"] == "two"
    assert kwargs["intake_transition_id"] == store.resident_record(rid)["intake_transition_id"]

    # The original page still says low, but the finishing turn has just
    # supplied a newer reading. Reopen the queue without a second restart.
    restored = {**source, "quota_reserve": {**source["quota_reserve"], "remaining": 99,
                                             "status": "available", "observed_at": time.time()}}
    monkeypatch.setattr(observer.execution_port, "service", lambda: SimpleNamespace(
        accounts=lambda: {"accounts": [restored, peer]}))
    current = store.resident_record(rid)
    assert not observer._migrate_closed(resident_catalog.get_catalog(), current,
                                        current["execution_settings"], source, [source, peer])
    assert len(calls) == 1
    assert store.resident_record(rid)["intake_open"]


def test_facade_registration_recovers_only_observed_quota_closures(catalog, monkeypatch):
    from tests.support.family_test_support import set_role

    rid, = populate(1, routes=[("codex", "one")])
    service = SimpleNamespace(accounts=lambda: {"accounts": [observation()]})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    wake = []
    monkeypatch.setattr(observer, "wake_execution_binding", wake.append)
    get = resident_catalog.get_catalog().get
    observer.reconcile_quota_intake(resident_ids=[rid])
    before = get(rid)
    assert not before["intake_open"] and before["intake_transition_id"].startswith("quota:")
    set_role(rid, family_id="fbi_000000000001", role="facade")
    observer.reconcile_quota_intake()
    assert get(rid)["intake_open"] and wake == [rid]
    management._commit_manual_resident_intake_state(get(rid), "closed", allow_quota_override=False)
    observer._recover_facade_intake(before)
    observer.reconcile_quota_intake(resident_ids=[rid])
    assert not get(rid)["intake_open"] and wake == [rid]


def test_notice_reads_are_batched_for_healthy_and_idle_members(catalog):
    from contextlib import contextmanager

    database = resident_catalog.get_catalog().state_store.database
    reads = []

    @contextmanager
    def read():
        with database.read() as c:
            def execute(*args):
                reads.append(1)
                return c.execute(*args)
            yield SimpleNamespace(execute=execute)

    # No transitions or work, so even an entire page needs no write.
    account = observation()
    quota = account["quota_reserve"]
    quota["close_threshold"]["metric"] = "percent"
    members = [({"resident_id": f"resident_{i:012x}",
                 "execution_settings": {"auto_switch_on_quota": True},
                 "family": {"family_id": "fbi_000000000001", "role": "member"}}, account, False)
               for i in range(128)]
    quota["remaining"] = 60
    observer.low_quota.observe(SimpleNamespace(read=read), members, [account])
    assert len(reads) == 1
    reads.clear()
    quota["remaining"] = 1
    observer.low_quota.observe(SimpleNamespace(read=read), members, [account])
    assert len(reads) == 3
    reads.clear()
    quota["fresh"] = False
    observer.low_quota.observe(SimpleNamespace(read=read), members, [account])
    assert not reads


def test_subscription_targets_session_then_expires_and_compensates_takeover(catalog, monkeypatch):
    from contextlib import nullcontext
    from threading import Event
    from management_common.portal.database import _database_schema
    from management_common.state import notifications
    from tests.support.agent_data_test_support import register_session

    first, second, unrelated = populate(3, routes=[("codex", "one"), ("codex", "two"), ("codex", "two")])
    owner = resident_catalog.get_catalog()
    get = owner.get
    account = observation()
    now = account["quota_reserve"]["observed_at"]
    accounts = [account, {**account, "account_id": "codex_two", "backend_route_id": "two", "quota_reserve": {}}]
    service = SimpleNamespace(accounts=lambda: {"accounts": accounts})
    monkeypatch.setattr(observer.execution_port, "service", lambda: service)
    monkeypatch.setattr(observer, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(observer, "wake_execution_binding", lambda rid: None)
    read = owner.get_identity_records
    touched = []
    monkeypatch.setattr(owner, "get_identity_records", lambda ids: touched.extend(ids) or read(ids))
    stop = Event()
    owns = True

    def events():
        nonlocal owns, now
        assert not get(first)["intake_open"]
        touched.clear()
        yield [f"{_database_schema('execution_account_observations')}:account_quota:codex_one"]
        assert not touched
        record = get(second)
        register_session(record, "changed-session", backend_route_id="one")
        ref = observer.resident_backend.session_record(record)["provider_session_ref"]
        touched.clear()
        yield [f"{_database_schema('agent')}:chat_route:{ref}"] * 2
        assert touched == [second]
        assert not get(second)["intake_open"] and get(unrelated)["intake_open"]
        now += 31
        yield []
        assert get(first)["intake_open"] and get(second)["intake_open"]
        owns = False
        accounts[0] = {**account, "quota_reserve": {**account["quota_reserve"], "observed_at": now}}
        yield []
        assert get(first)["intake_open"]
        owns = True
        yield []
        assert not get(first)["intake_open"] and not get(second)["intake_open"]
        stop.set()
        yield []

    batches = events()
    subscription = SimpleNamespace(notifies=lambda **kw: [SimpleNamespace(payload=p) for p in next(batches)])
    monkeypatch.setattr(notifications, "subscribe", lambda *args: nullcontext(subscription))
    observer.QuotaIntakeObserver().watch(stop, lambda: owns)


def test_empty_service_binding_controls_admission_and_quota_candidates(catalog, monkeypatch):
    """已绑定的空服务路线优先于旧配置，权限、账号展示和额度接单使用同一账号。"""
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    from management_portal.society_service.resident import backend, execution_domain
    from tests.support.agent_data_test_support import register_session

    # The catalog fixture restores its original Provider map on teardown.
    AGENT_PROVIDERS["kimi"] = AGENT_PROVIDERS.original["kimi"]
    rid, other = populate(2, routes=[("kimi", "subscription")])
    owner = resident_catalog.get_catalog()
    record = owner.get(rid)
    register_session(record, "saved-service", backend_route_id="")
    checked = []
    monkeypatch.setattr(execution_domain, "require_backend_use",
                        lambda _, provider, route: checked.append((provider, route)))
    execution_domain.bind_before_execution(record, "sample_admin")
    assert checked == [("kimi", "")]
    assert backend.execution_account(record)["account_id"] == "kimi_default"
    account = {**observation(), "account_id": "kimi_default", "provider": "kimi", "backend_route_id": ""}
    monkeypatch.setattr(observer, "_accounts", lambda: [account])
    observer.reconcile_quota_intake()
    assert not owner.get(rid)["intake_open"]
    assert owner.get(other)["intake_open"]
