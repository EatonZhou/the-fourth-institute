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
from management_portal.resources import business_tasks as tasks
from management_portal.resources import business_tasks_runtime as runtime
from management_portal.resources import business_tasks_store as store
from tests.support.feature_storage_installation_support import database_environment


def enqueue(c, task_id, *, ttl=60, payload=None):
    return tasks.enqueue(c, kind="fixture", task_id=task_id, payload=payload or {},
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
            tasks.enqueue(c, kind="fixture", task_id="bad", payload={}, deadline_at=datetime(2030, 1, 1))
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
        return store.claim(c, owner, ["fixture"], expired=False, limit=1, lease_seconds=30)
    with db.transaction() as c:
        enqueue(c, "replay")
        assert store.elect(c, "first", 30)
        original, = claim(c, "first")
    with db.transaction() as c:
        assert not store.elect(c, "second", 30)
        c.execute("UPDATE scanner SET lease_until=now()")
        assert store.elect(c, "second", 30)
        assert not claim(c, "second")
        c.execute("UPDATE tasks SET lease_until=now()")
        store.renew(c, [original], 60)
        replacement, = claim(c, "second")
    with db.transaction() as c:
        store.release_scanner(c, "first")
        assert not store.elect(c, "first", 30)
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
        if hook == "business_tasks.handlers":
            return [("fixture", lambda: tasks.register("fixture", run, expire))]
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
        until(lambda: read_job(db, "blocked")["last_error"] == "RuntimeError")
        with db.transaction() as c:
            c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='blocked'")
        until(lambda: read_job(db, "blocked")["state"] == "failed")
        assert expired == [("blocked", runtime.DEADLINE_REASON)] * 2
        release.set()
        with db.transaction() as c:
            enqueue(c, "poll")
        until(lambda: read_job(db, "poll")["last_error"] == "OSError")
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
        assert c.execute("SELECT owner FROM scanner").fetchone()[0] is None


def test_installed_domains_register_on_cold_and_repeated_web_start(monkeypatch):
    from management_common.feature_contributions import contributions

    monkeypatch.setattr(runtime, "_HANDLERS", {})
    dispatch_tables = []
    monkeypatch.setattr(runtime.Scanner, "start", lambda scanner: dispatch_tables.append(scanner.handlers))
    parts = contributions("business_tasks.handlers")
    for _ in range(2):
        runtime.web_lifespan(parts)
    first, second = dispatch_tables
    assert first == second
    assert "workbench.generation" in first
    assert "society.resident_terminal" in first
    assert all(callable(run) and callable(expire) for run, expire in first.values())

