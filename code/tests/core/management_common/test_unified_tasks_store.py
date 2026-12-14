"""Unified task admission, service ownership, scheduling and offline upgrade on disposable Postgres.

:module: platform.core
"""

from datetime import timedelta

import psycopg
import pytest
from psycopg.rows import dict_row

from management_common.tasks import store
from management_common.tasks.kinds import policies as task_policies, TaskKind
from management_common.tasks.schema import schema

from tests.support import feature_storage_installation_support

database_environment = feature_storage_installation_support.database_environment


@pytest.fixture(autouse=True)
def policies(monkeypatch):
    lifetime = timedelta(hours=2)
    monkeypatch.setitem(task_policies(), "fixture.a", TaskKind("Web", lifetime))
    monkeypatch.setitem(task_policies(), "fixture.b", TaskKind("Web", lifetime))
    monkeypatch.setitem(
        task_policies(),
        "fixture.delivery",
        TaskKind(
            "SocietyService",
            lifetime,
            order_by=("subject",),
            merge_by=("subject", "message"),
        ),
    )


def delivery(c, revision, message="m", actor="alice"):
    return store.enqueue(
        c,
        kind="fixture.delivery",
        task_id=revision,
        subject="resident-A",
        actor=actor,
        payload={"message": message, "revision": revision},
    )


def take(c, revision, owner="worker", service="SocietyService"):
    return store.claim_one(c, owner, "fixture.delivery", revision, owner_service=service, lease_seconds=30)


def test_merge_replay_and_fifo_with_running_predecessor(database_environment):
    store.install()
    db = store.database()
    with db.transaction() as c:
        assert delivery(c, "rev1")
        assert delivery(c, "rev2", actor="bob")
        assert not delivery(c, "rev1")
        with pytest.raises(ValueError, match="different business facts"):
            delivery(c, "rev1", actor="bob")
        merged = store.read_task(c, "fixture.delivery", "rev1")
        assert (merged["task_id"], merged["actor"], merged["payload"]["revision"]) == ("rev2", "bob", "rev2")
        assert next(iter(c.execute("SELECT merged_inputs FROM tasks WHERE merged_inputs <> '{}'").fetchone()["merged_inputs"].values()))[2] == "alice"
        assert not store.request_cancel(c, "fixture.delivery", "rev1")
        assert not take(c, "rev1")
        assert not take(c, "rev2", service="Web")
        first = take(c, "rev2")
        assert first["deadline_at"] - first["created_at"] > timedelta(minutes=119)
        assert delivery(c, "rev3")
        assert delivery(c, "other", message="other")
        assert delivery(c, "rev4")
        assert not take(c, "rev4")
        assert not take(c, "other")
        assert store.finish(c, first, delay=10, error="waiting for provider")
        assert not take(c, "rev2")
        assert not take(c, "other")
        c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='rev2'")
        second = take(c, "rev2")
        assert store.finish(c, second)
        assert not take(c, "other")
        newest = take(c, "rev4")
        assert store.finish(c, newest)
        assert take(c, "other")
        assert [row["task_id"] for row in store.list_tasks(c, subject="resident-A", unfinished=True)] == [
            "other"
        ]
        assert [row["task_id"] for row in store.list_tasks(c, actor="bob")] == ["rev2"]
        assert not delivery(c, "rev1")


def test_owner_rotation_expiry_and_fencing(database_environment):
    store.install()
    with store.database().transaction() as c:
        for key in ("a1", "a2", "b1"):
            store.enqueue(c, kind="fixture." + key[0], task_id=key, payload={})
        assert store.elect(c, "scanner", 30, owner_service="Web")
        assert store.elect(c, "other", 30, owner_service="SocietyService")

        def batch(expired=False):
            return store.claim(
                c,
                "scanner",
                [] if expired else ["fixture.a", "fixture.b"],
                owner_service="Web",
                expired=expired,
                lease_seconds=30,
                limit=1,
            )

        assert [batch()[0]["kind"] for _ in range(3)] == ["fixture.a", "fixture.b", "fixture.a"]
        c.execute("UPDATE tasks SET deadline_at=now(),lease_until=now(),last_error='business failure' WHERE task_id='b1'")
        (expired,) = batch(expired=True)
        assert expired["state"] == "expiring"
        assert store.finish(c, expired, delay=10, error="retry cleanup")
        assert not batch(expired=True)
        c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='b1'")
        (replacement,) = batch(expired=True)
        assert not store.finish(c, expired, state="succeeded")
        assert store.finish(c, replacement, error="没有处理方")
        final = store.read_task(c, "fixture.b", "b1")
        assert (final["state"], final["last_error"]) == ("failed", "business failure\n" + store.DEADLINE_REASON + "\n没有处理方")
        assert final["ended_at"] and final["attempts"] == 3


def test_owner_scan_continues_past_unregistered_kinds(database_environment):
    store.install()
    with store.database().transaction() as c:
        c.execute("""INSERT INTO tasks(kind,task_id,owner_service,payload,deadline_at,next_attempt_at)
                     SELECT 'removed.kind', i::text, 'Web', '{}', now()+interval '1 hour',
                            now()-interval '5 minutes' FROM generate_series(1,80) i""")
        c.execute("""INSERT INTO tasks(kind,task_id,owner_service,payload,deadline_at,next_attempt_at)
                     VALUES ('registered.kind','due','Web','{}',now()+interval '1 hour',now()),
                            ('removed.kind','expired','Web','{}',now()-interval '1 hour',now())""")
        jobs = store.claim(c, "fixture", ["registered.kind"], expired=False, limit=2, lease_seconds=30, owner_service="Web")
        assert [(j["kind"], j["task_id"]) for j in jobs] == [("registered.kind", "due")]
        expired = store.claim(c, "fixture", ["registered.kind"], expired=True, limit=2, lease_seconds=30, owner_service="Web")
        assert [(j["kind"], j["task_id"]) for j in expired] == [("removed.kind", "expired")]


def test_skip_locked_progress_cancellation_and_commit_notifications(database_environment):
    dsn, _ = database_environment
    store.install()
    with psycopg.connect(dsn, row_factory=dict_row) as first, psycopg.connect(dsn) as second:
        with psycopg.connect(dsn, autocommit=True) as listener:
            listener.execute("LISTEN tfi_changes")
            delivery(first, "locked")
            assert not store.read_task(second, "fixture.delivery", "locked")
            assert not list(listener.notifies(timeout=0.1, stop_after=1))
            first.commit()
            assert any(event.payload == schema().strip('"') + ":task_wake:SocietyService"
                       for event in listener.notifies(timeout=2, stop_after=2))
        assert not delivery(second, "locked")
        second.commit()
        job = take(first, "locked")
        second.execute("SET LOCAL lock_timeout='1s'")
        assert take(second, "locked", owner="second") is None
        first.commit()
        assert store.update_progress(first, job, {"count": 1})
        assert not store.update_progress(first, job, {"count": 1}, force=True)
        assert not store.update_progress(first, job, {"count": 2}, min_interval=30)
        first.commit()
        assert store.request_cancel(second, "fixture.delivery", "locked")
        assert not store.request_cancel(second, "fixture.delivery", "locked")
        second.commit()
        assert store.finish(first, job, progress={"count": 2}, result_ref={"id": "artifact"})
        row = store.read_task(first, job["kind"], job["task_id"])
        assert (row["state"], row["progress"], row["result_ref"]) == (
            "cancelled",
            {"count": 2},
            {"id": "artifact"},
        )
        assert row["ended_at"] and row["cancel_requested_at"]
        assert not store.update_progress(first, job, {"count": 3}, force=True)


# The previous schema's anonymous checks deliberately keep their original PostgreSQL-generated names.
LEGACY = """
CREATE TABLE tasks (
 kind text NOT NULL,task_id text NOT NULL,payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),
 deadline_at timestamptz NOT NULL,state text NOT NULL DEFAULT 'queued'
 CHECK(state IN ('queued','running','expiring','succeeded','failed')),next_attempt_at timestamptz NOT NULL,
 lease_owner text,lease_until timestamptz,attempts bigint NOT NULL DEFAULT 0,last_error text NOT NULL DEFAULT '',
 PRIMARY KEY(kind,task_id), CHECK((lease_owner IS NULL)=(lease_until IS NULL)),
 CHECK(state<>'running' OR lease_owner IS NOT NULL),CHECK(state IN ('running','expiring') OR lease_owner IS NULL));
CREATE TABLE scanner(singleton boolean PRIMARY KEY CHECK(singleton),owner text,lease_until timestamptz);
INSERT INTO scanner VALUES(true,'old-web',now()+interval '10 minutes')
"""


def test_concurrent_merge_and_rollback_preserve_action_identity(database_environment):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    store.install()
    dsn, _ = database_environment
    new_input = Event()

    # Each connection gets its own transaction. The first uncommitted input must
    # survive a second writer rolling back a replacement under the same merge key.
    def second_writer():
        with psycopg.connect(dsn, row_factory=dict_row) as c:
            c.execute("SET LOCAL lock_timeout='4s'")
            new_input.set()
            assert delivery(c, "second", actor="bob")
            row = store.read_task(c, "fixture.delivery", "first")
            assert (row["task_id"], row["actor"]) == ("second", "bob")
            c.rollback()

    with psycopg.connect(dsn, row_factory=dict_row) as c, ThreadPoolExecutor(max_workers=1) as pool:
        assert delivery(c, "first")
        pending = pool.submit(second_writer)
        assert new_input.wait(3)
        c.commit()
        pending.result(timeout=6)
        assert store.read_task(c, "fixture.delivery", "first")["actor"] == "alice"
        assert store.read_task(c, "fixture.delivery", "second") is None
        assert delivery(c, "second", actor="bob")
        assert not delivery(c, "first")
        assert not delivery(c, "second", actor="bob")


def test_committed_change_hint_and_superseded_viewers(database_environment):
    import json

    from management_portal.notifications.task_changes import forward

    dsn, _ = database_environment
    store.install()
    messages = []

    class Hub:
        def publish(self, subject, payload):
            messages.append((subject, payload))

    hub = Hub()
    with psycopg.connect(dsn, autocommit=True) as listener, psycopg.connect(dsn) as writer:
        listener.execute("LISTEN tfi_changes")
        delivery(writer, "withdrawn")
        writer.rollback()
        delivery(writer, "first")
        assert not list(listener.notifies(timeout=0.1, stop_after=1))
        writer.commit()
        hint = next(h for h in listener.notifies(timeout=2) if ":task:" in h.payload)
        prefix, payload = hint.payload.split(":", 1)
        assert prefix == schema().strip('"')
        assert json.loads(payload.removeprefix("task:")) == ["fixture.delivery", "first"]
        forward(hub, payload)
        assert messages.pop() == (
            "portal.task.changed.identity",
            {"kind": "fixture.delivery", "task_id": "first"},
        )
        delivery(writer, "new", actor="bob")
        writer.commit()
        hint = next(h for h in listener.notifies(timeout=2) if ":task:" in h.payload)
        forward(hub, hint.payload.split(":", 1)[1])
        assert messages.pop() == ("portal.gateway.reconnected", {})


def test_owner_reports_match_scope_and_attempt_before_changing_the_row(database_environment):
    """属主回报只改当前代次，保留并发写入的事实和已结束任务的历史。"""
    store.install()
    db = store.database()
    with db.transaction() as c:
        store.enqueue(c, kind="fixture.a", task_id="id", actor="owner", payload={"keep": True})
        assert store.record(c, "fixture.a", "id", match=store.Match(actor="owner", admitted_here=True), merge={"payload": {"new": 1}})
    with db.transaction() as c:
        assert not store.record(c, "fixture.a", "id", match=store.Match(admitted_here=True), merge={"payload": {"late": 1}})
        job = store.claim_one(c, "worker", "fixture.a", "id", owner_service="Web", lease_seconds=30)
        stale = {**job, "attempts": job["attempts"] - 1}
        assert not store.record(c, "fixture.a", "id", match=store.Match(attempt=stale), terminal="failed")
        assert store.record(c, "fixture.a", "id", match=store.Match(attempt=job, missing=("progress", "dispatched")),
                            merge={"progress": {"dispatched": True}})
        assert not store.record(c, "fixture.a", "id", match=store.Match(attempt=job, missing=("progress", "dispatched")),
                                merge={"progress": {"dispatched": True}})
        assert store.record(c, "fixture.a", "id", match=store.Match(attempt=job), terminal="succeeded",
                            remove={"payload": [("new",)]}, merge={"result_ref": {"id": "done"}})
        assert not store.record(c, "fixture.a", "id", match=store.Match(attempt=job), terminal="failed")
        row = store.read_task(c, "fixture.a", "id")
        assert (row["payload"], row["result_ref"], row["progress"]) == ({"keep": True}, {"id": "done"}, {"dispatched": True})
        assert row["lease_owner"] is None and row["ended_at"] is not None


def test_owner_task_reports_are_atomic_with_the_domain_transaction(database_environment):
    """负责人写入回滚时，任务事实、观察与终态一起回滚。"""
    store.install()
    db = store.database()
    with db.transaction() as c:
        store.enqueue(c, kind="fixture.a", task_id="rollback", payload={"frozen": True})
    with pytest.raises(RuntimeError, match="rollback"):
        with db.transaction() as c:
            assert store.record(c, "fixture.a", "rollback", merge={"progress": {"count": 1}}, terminal="succeeded")
            raise RuntimeError("rollback")
    with db.read() as c:
        row = store.read_task(c, "fixture.a", "rollback")
        assert row["state"] == "queued" and row["progress"] == {} and row["ended_at"] is None


def test_reclaimed_manual_lease_fences_the_previous_attempt(database_environment):
    store.install()
    db = store.database()
    with db.transaction() as c:
        store.enqueue(c, kind="fixture.a", task_id="manual", payload={})
        assert store.acquire_lease(c, "fixture.a", "manual", "claim-one", 60, {})
        first = store.read_task(c, "fixture.a", "manual")
        assert not store.acquire_lease(c, "fixture.a", "manual", "claim-two", 60, {})
        c.execute("UPDATE tasks SET lease_until=now() WHERE task_id='manual'")
        assert store.acquire_lease(c, "fixture.a", "manual", "claim-two", 60, {})
        second = store.read_task(c, "fixture.a", "manual")
        assert not store.renew_lease(c, first, 60)
        assert not store.finish(c, first, state="failed")
        assert store.finish(c, second, delay=20)
        assert store.read_task(c, "fixture.a", "manual")["last_error"] == ""


def test_deadline_before_first_claim_skips_run_and_preserves_cause(database_environment):
    from management_common.clock import utc_now
    from management_common.tasks import runtime

    store.install()
    expired = []
    handlers = {"fixture.a": (lambda *_: pytest.fail("expired task ran"),
                              lambda key, payload, reason: expired.append(reason))}
    scanner = runtime.Scanner(handlers, "Web")
    with scanner.database.transaction() as c:
        store.enqueue(c, kind="fixture.a", task_id="late", payload={}, deadline_at=utc_now()-timedelta(hours=1))
        assert not store.claim_one(c, scanner.owner, "fixture.a", "late", owner_service="Web", lease_seconds=30)
        claim = store.claim_one(c, scanner.owner, "fixture.a", "late", owner_service="Web", lease_seconds=30, expired=True)
        assert claim["state"] == "expiring" and claim["attempts"] == 1
    scanner._run_job(claim)
    with scanner.database.read() as c:
        task = store.read_task(c, "fixture.a", "late")
    assert (task["state"], task["last_error"], expired) == ("failed", store.DEADLINE_REASON, [store.DEADLINE_REASON])


class CountStatements:
    def __init__(self, connection):
        self.raw = connection.raw
        self.connection = connection
        self.count = 0

    def execute(self, *args, **kwargs):
        self.count += 1
        return self.connection.execute(*args, **kwargs)


def test_fresh_delivery_admits_in_two_statements_and_retains_terminal_on_republish(database_environment, monkeypatch):
    from types import SimpleNamespace

    from management_portal.society_service.resident import delivery_storage

    store.install()
    accepted = []
    callbacks = []
    monkeypatch.setattr(delivery_storage, "resident_domain_port", SimpleNamespace(
        record_accepted_input=lambda *args: accepted.append(args),
    ))
    monkeypatch.setattr(delivery_storage.tasks, "after_commit", callbacks.append)
    with store.database().transaction() as c:
        counter = CountStatements(c)
        delivery_storage.enqueue(counter, "r", "m", 1, "alice", fresh=True)
        assert counter.count == 2
        assert callbacks == [] and accepted == [(counter, "r", "m")]
        kind = delivery_storage.tasks.DELIVERY
        first = store.read_task(c, kind, "r:1:m")
        assert first["state"] == "queued" and not first["payload"]["terminal_pending"]
        delivery_storage.stage(c, "r", "m", 2, True, "alice", immediate=False)
        delivery_storage.enqueue(c, "r", "m", 3, "alice")
        assert len(callbacks) == 1
        latest = store.read_task(c, kind, "r:1:m")
        assert latest["task_id"] == "r:3:m" and latest["payload"]["terminal_pending"]
        assert latest["created_at"] == first["created_at"]


def test_merge_does_not_move_work_between_ordered_streams(database_environment, monkeypatch):
    monkeypatch.setitem(task_policies(), "fixture.delivery", TaskKind(
        "SocietyService", timedelta(hours=1), order_by=("subject",), merge_by=("message",),
    ))
    store.install()
    with store.database().transaction() as c:
        assert delivery(c, "one")
        with pytest.raises(ValueError, match="order queue"):
            store.enqueue(c, kind="fixture.delivery", task_id="two", subject="resident-B", payload={"message": "m"})
        assert store.read_task(c, "fixture.delivery", "two") is None
        assert take(c, "one")["subject"] == "resident-A"


def test_scanner_claims_and_renews_a_fair_batch_with_per_attempt_fences(database_environment):
    store.install()
    with store.database().transaction() as c:
        for key in ("a1", "a2", "a3", "b1", "b2"):
            store.enqueue(c, kind="fixture." + key[0], task_id=key, payload={})
        counter = CountStatements(c)
        jobs = store.claim(counter, "worker", ["fixture.b", "fixture.a"], owner_service="Web",
                           expired=False, limit=3, lease_seconds=10)
        assert counter.count == 1
        assert [job["task_id"] for job in jobs] == ["a1", "b1", "a2"]
        store.renew(counter, [jobs[0], {**jobs[1], "attempts": 0}, jobs[2]], 60)
        assert counter.count == 2
        renewed = [store.read_task(c, job["kind"], job["task_id"])["lease_until"] > job["lease_until"]
                   for job in jobs]
        assert renewed == [True, False, True]
        more = store.claim(c, "worker", ["fixture.a", "fixture.b"], owner_service="Web",
                           expired=False, limit=5, lease_seconds=10)
        assert [job["task_id"] for job in more] == ["b2", "a3"]


def test_scanner_skips_locked_and_delayed_heads_without_claiming_their_tails(database_environment):
    dsn, _ = database_environment
    store.install()
    db = store.database()
    kind = "fixture.delivery"
    with db.transaction() as c:
        assert delivery(c, "first")
        assert delivery(c, "tail", message="second")
        assert store.enqueue(c, kind=kind, task_id="other", payload={"message": "third"}, subject="resident-B")
    with psycopg.connect(dsn) as blocker:
        blocker.execute(f"SELECT 1 FROM {schema()}.tasks WHERE task_id='first' FOR UPDATE")
        with db.transaction() as c:
            c.execute("SET LOCAL lock_timeout='1s'")
            jobs = store.claim(c, "worker", [kind], owner_service="SocietyService",
                               expired=False, limit=8, lease_seconds=30)
            assert [job["task_id"] for job in jobs] == ["other"]
    with db.transaction() as c:
        assert store.finish(c, take(c, "first"), delay=12)
        counter = CountStatements(c)
        schedule = store.scan_schedule(counter, "SocietyService", [kind], [], run_slots=8, expiry_slots=2)
        assert counter.count == 1 and 0 < schedule.delay <= 12
        assert not schedule.cancellations and not schedule.expired and not schedule.runnable
        assert store.request_cancel(c, kind, "first")
        assert store.scan_schedule(c, "SocietyService", [kind], [], run_slots=8, expiry_slots=2).cancellations
        assert store.settle_cancellations(c, "SocietyService", [], 8) == 1
        assert take(c, "tail")
