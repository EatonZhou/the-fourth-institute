"""Transactional admission, Web election, lease replay and bounded business-task execution.

:module: resource.service
:design: decision_86aed2f0e8c7
"""
import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from management_common.portal.database import portal_database
from management_common.tasks import runtime
from management_common.tasks import store
from management_common.tasks.kinds import policies as task_policies, TaskKind
from tests.support.feature_storage_installation_support import database_environment


@pytest.fixture(autouse=True)
def fixture_kind(monkeypatch):
    monkeypatch.setitem(task_policies(), "fixture", TaskKind("Web", timedelta(minutes=1)))


def enqueue(c, task_id, *, ttl=60, payload=None):
    return store.enqueue(c, kind="fixture", task_id=task_id, payload=payload or {},
                         deadline_at=datetime.now(timezone.utc) + timedelta(seconds=ttl))


def read_job(db, task_id):
    with db.read() as c:
        row = c.execute("SELECT * FROM tasks WHERE kind='fixture' AND task_id=%s", (task_id,)).fetchone()
    return dict(row) if row else None


def until(get, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if value := get():
            return value
        time.sleep(.02)
    pytest.fail("Timed out waiting for business task state")


def test_domain_transaction_visibility_and_replay(database_environment):
    domain = portal_database(schema="domain")
    with domain.install_schema() as c:
        c.execute("CREATE TABLE jobs (id text PRIMARY KEY)")
    with pytest.raises(psycopg.errors.UndefinedTable), domain.transaction() as c:
        enqueue(c, "cold")
    db = store.database()
    store.install()
    with pytest.raises(RuntimeError, match="rollback"), domain.transaction() as c:
        c.execute("INSERT INTO jobs VALUES ('atomic')")
        assert enqueue(c, "atomic")
        assert read_job(db, "atomic") is None
        raise RuntimeError("rollback")
    assert read_job(db, "atomic") is None
    with domain.transaction() as c:
        c.execute("INSERT INTO jobs VALUES ('atomic')")
        assert enqueue(c, "atomic", payload={"job_id": "atomic"})
    store.install()
    before = read_job(db, "atomic")
    with domain.transaction() as c:
        assert not enqueue(c, "atomic", ttl=1, payload={"job_id": "atomic"})
        with pytest.raises(ValueError, match="different business facts"):
            enqueue(c, "atomic")
        with pytest.raises(ValueError, match="timezone"):
            store.enqueue(c, kind="fixture", task_id="bad", payload={}, deadline_at=datetime(2030, 1, 1))
        with pytest.raises(ValueError, match="credentials"):
            enqueue(c, "bad", payload={"facts": [{"authorization": "fixture"}]})
    assert read_job(db, "atomic") == before
    assert read_job(db, "bad") is None
    with psycopg.connect(database_environment[0], autocommit=True) as raw:
        with pytest.raises(ValueError, match="domain transaction"):
            enqueue(raw, "autocommit")
        with raw.transaction():
            assert enqueue(raw, "explicit")


def test_expired_scanner_and_attempt_cannot_complete_reclaimed_job(database_environment):
    store.install()
    db = store.database()
    def claim(c, owner):
        return store.claim(c, owner, ["fixture"], owner_service="Web", expired=False, limit=1, lease_seconds=30)
    with db.transaction() as c:
        enqueue(c, "replay")
        assert store.elect(c, "first", 30, owner_service="Web")
        original, = claim(c, "first")
    with db.transaction() as c:
        assert not store.elect(c, "second", 30, owner_service="Web")
        c.execute("UPDATE scanner SET lease_until=now() WHERE owner_service='Web'")
        assert store.elect(c, "second", 30, owner_service="Web")
        assert not claim(c, "second")
        c.execute("UPDATE tasks SET lease_until=now()")
        store.renew(c, [original], 60)
        replacement, = claim(c, "second")
    with db.transaction() as c:
        store.release_scanner(c, "first", owner_service="Web")
        assert not store.elect(c, "first", 30, owner_service="Web")
        store.finish(c, original)
        assert not claim(c, "first")
    assert read_job(db, "replay")["lease_owner"] == "second"
    with db.transaction() as c:
        store.finish(c, replacement)
    assert read_job(db, "replay")["state"] == "succeeded"
    assert read_job(db, "replay")["attempts"] == 2


def test_web_lifespan_runs_retries_and_records_expiry(database_environment, monkeypatch):
    from management_portal.web import asgi, web_instruction_server
    store.install()
    db = store.database()
    monkeypatch.setattr(runtime, "_HANDLERS", {})
    monkeypatch.setattr(runtime, "POLL_SECONDS", .02)
    monkeypatch.setattr(runtime, "LEASE_SECONDS", 1)
    monkeypatch.setattr(runtime, "RUN_SLOTS", 1)
    started = threading.Event()
    release = threading.Event()
    expired = []
    polls = []

    def run(task_id, payload):
        if task_id == "blocked":
            started.set()
            assert release.wait(12)
            return None
        polls.append(task_id)
        if len(polls) == 1:
            raise OSError("fixture-sensitive-detail")
        return .03 if len(polls) == 2 else None

    def expire(task_id, payload, reason):
        expired.append((task_id, reason))
        if len(expired) == 1:
            raise RuntimeError("domain not ready")

    def parts(hook):
        if hook == "business_tasks.handlers.Web":
            return [("fixture", lambda: runtime.register("fixture", run, expire))]
        return []

    monkeypatch.setattr(asgi, "contributions", parts)
    monkeypatch.setattr(asgi, "ensure_notification_listener", lambda: None)
    monkeypatch.setattr(web_instruction_server, "start_web_instruction_server", lambda: None)

    def exercise():
        with db.transaction() as c:
            enqueue(c, "blocked")
        assert started.wait(8)
        initial = read_job(db, "blocked")
        until(lambda: read_job(db, "blocked")["lease_until"] > initial["lease_until"])
        with db.transaction() as c:
            # Simulate passage of the deadline while the only run slot stays busy.
            c.execute("UPDATE tasks SET deadline_at=now(), lease_until=now() WHERE task_id='blocked'")
        until(lambda: read_job(db, "blocked")["last_error"].endswith("RuntimeError: domain not ready"))
        with db.transaction() as c:
            c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='blocked'")
        until(lambda: read_job(db, "blocked")["state"] == "failed")
        assert expired[0] == ("blocked", store.DEADLINE_REASON)
        assert expired[1][1].startswith(store.DEADLINE_REASON + "\n")
        assert expired[1][1].endswith("RuntimeError: domain not ready")
        assert read_job(db, "blocked")["last_error"] == expired[1][1]
        release.set()
        with db.transaction() as c:
            enqueue(c, "poll")
        until(lambda: read_job(db, "poll")["last_error"].endswith("OSError: fixture-sensitive-detail"))
        with db.transaction() as c:
            c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='poll'")
        until(lambda: read_job(db, "poll")["state"] == "succeeded")
        assert polls == ["poll"] * 3
        assert read_job(db, "blocked")["state"] == "failed"

    async def serve():
        async with asgi.lifespan(asgi.app):
            try:
                await asyncio.to_thread(exercise)
            finally:
                release.set()
    asyncio.run(serve())
    with db.read() as c:
        assert c.execute("SELECT owner FROM scanner WHERE owner_service='Web'").fetchone()[0] is None


def test_installed_domains_register_on_cold_and_repeated_web_start(monkeypatch):
    from management_common.feature_contributions import contributions

    monkeypatch.setattr(runtime, "_HANDLERS", {})
    dispatch_tables = []
    monkeypatch.setattr(runtime.Scanner, "start", lambda scanner: dispatch_tables.append(scanner.handlers))
    monkeypatch.setattr(runtime.Scanner, "stop", lambda scanner: None)
    parts = contributions("business_tasks.handlers.Web")
    for _ in range(2):
        runtime.service_lifespan("Web", parts)()
    first, second = dispatch_tables
    assert first == second
    assert "workbench.generation" in first
    assert "society.resident_terminal" not in first
    for handlers in first.values():
        assert len(handlers) in (2, 3) and all(callable(callback) for callback in handlers)


def test_owner_handles_cancellation_and_uninstalled_kind_at_deadline(database_environment):
    store.install()
    db = store.database()
    scanner = runtime.Scanner({}, "Web")
    with db.transaction() as c:
        enqueue(c, "cancelled")
        enqueue(c, "no-handler", ttl=-1)
        enqueue(c, "still-waiting")
        c.execute("UPDATE tasks SET cancel_requested_at=now() WHERE task_id='cancelled'")
    scanner._scan()
    for _, thread in scanner.workers:
        thread.join(5)
    assert read_job(db, "cancelled")["state"] == "cancelled"
    unavailable = read_job(db, "no-handler")
    assert (unavailable["state"], unavailable["last_error"]) == ("failed", store.expiry_reason("", reconciliation_error="没有处理方"))
    assert read_job(db, "still-waiting")["state"] == "queued"


def test_immediate_advance_claims_once(database_environment):
    store.install()
    db = store.database()
    called = []
    from management_common.tasks.store import current_attempt

    def run(key, facts):
        attempt = current_attempt()
        called.append((key, attempt["lease_owner"], attempt["attempts"]))

    scanner = runtime.Scanner({"fixture": (run, None)}, "Web")
    with db.transaction() as c:
        enqueue(c, "immediate")
    assert scanner.advance("fixture", "immediate")
    assert not scanner.advance("fixture", "immediate")
    scanner.workers[0][1].join(5)
    assert called == [("immediate", scanner.owner, 1)]
    assert current_attempt() is None
    assert read_job(db, "immediate")["state"] == "succeeded"


def test_committed_notification_wakes_owner_before_periodic_scan(database_environment, monkeypatch):
    from contextlib import contextmanager
    store.install()
    db = store.database()
    subscribed = threading.Event()
    initial_scan = threading.Event()
    called = threading.Event()
    original_listen = runtime.listen
    scanner = runtime.Scanner({"fixture": (lambda *_: called.set(), None)}, "Web")
    scan = scanner._scan

    @contextmanager
    def observed_listen(*args, **kwargs):
        with original_listen(*args, **kwargs) as connection:
            subscribed.set()
            yield connection

    def observed_scan():
        scan()
        if subscribed.is_set():
            initial_scan.set()

    monkeypatch.setattr(runtime, "listen", observed_listen)
    monkeypatch.setattr(runtime, "POLL_SECONDS", 60)
    monkeypatch.setattr(scanner, "_scan", observed_scan)
    scanner.start()
    try:
        assert initial_scan.wait(4)
        with db.transaction() as c:
            enqueue(c, "wake")
            assert not called.wait(.1)
        assert called.wait(4)
        until(lambda: read_job(db, "wake")["state"] == "succeeded")
    finally:
        scanner.stop()


def test_all_owners_can_elect_and_only_run_their_rows(database_environment, monkeypatch):
    store.install()
    db = store.database()
    owners = ("Web", "ResourceService", "ExecutionService", "SocietyService")
    observed = []
    scanners = []
    with db.transaction() as c:
        for owner in owners:
            kind = "fixture." + owner
            monkeypatch.setitem(task_policies(), kind, TaskKind(owner, timedelta(minutes=1)))
            store.enqueue(c, kind=kind, task_id=owner, payload={})
            def run(task_id, payload, expected=owner):
                observed.append((expected, task_id))
            scanners.append(runtime.Scanner({kind: (run, None)}, owner))
    for scanner in scanners:
        scanner._scan()
        for _, worker in scanner.workers:
            worker.join(5)
    assert sorted(observed) == sorted((owner, owner) for owner in owners)
    with db.read() as c:
        assert {row["owner_service"]: row["owner"] for row in c.execute(
            "SELECT owner_service, owner FROM scanner"
        )} == {scanner.owner_service: scanner.owner for scanner in scanners}


@pytest.mark.parametrize("lose_lease", [False, True])
def test_cancel_callback_waits_for_action_and_retries_until_stopped(database_environment, monkeypatch, lose_lease):
    store.install()
    db = store.database()
    started = threading.Event()
    release = threading.Event()
    calls = []

    def run(key, payload):
        calls.append("run")
        started.set()
        assert release.wait(8)

    def cancel(key, payload):
        assert release.is_set()
        calls.append("cancel")
        if calls.count("cancel") == 1:
            raise OSError("private diagnostic")
        if calls.count("cancel") == 2:
            return 10
        return None

    monkeypatch.setattr(runtime, "_HANDLERS", {})
    runtime.register("fixture", run, lambda *_: None, on_cancel=cancel)
    scanner = runtime.Scanner(runtime._HANDLERS, owner_service="Web")
    other = runtime.Scanner(runtime._HANDLERS, owner_service="Web")
    with db.transaction() as c:
        enqueue(c, "native")
    assert scanner.advance("fixture", "native")
    try:
        assert started.wait(4)
        with db.transaction() as c:
            assert store.request_cancel(c, "fixture", "native")
            assert not store.request_cancel(c, "fixture", "native")
            if lose_lease:
                c.execute("UPDATE tasks SET lease_until=now() WHERE task_id='native'")
        other._scan()
        for _, worker in other.workers:
            worker.join(3)
        assert calls == ["run"]
    finally:
        release.set()
        scanner.workers[0][1].join(4)
    for expected in ("OSError: private diagnostic", "", None):
        with db.transaction() as c:
            c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='native'")
        other._scan()
        for _, worker in other.workers:
            worker.join(4)
        row = read_job(db, "native")
        if expected is None:
            assert row["state"] == "cancelled" and row["ended_at"]
        else:
            assert row["state"] == "queued" and row["ended_at"] is None
            if expected:
                assert row["last_error"].startswith("Traceback") and row["last_error"].endswith(expected)
            else:
                assert row["last_error"] == ""
            assert row["next_attempt_at"] > row["updated_at"]
    assert not other.advance("fixture", "native")
    assert calls == ["run", "cancel", "cancel", "cancel"]
