"""Unified task admission, service ownership, scheduling and offline upgrade on disposable Postgres.

:module: platform.core
"""

from datetime import timedelta

import psycopg
import pytest
from psycopg.rows import dict_row

from management_common.tasks import store
from management_common.tasks.kinds import KINDS, TaskKind
from management_common.tasks.schema import schema
from scripts.migrations.unified_tasks_core import migrate, verify
from tests.support import feature_storage_installation_support

database_environment = feature_storage_installation_support.database_environment


@pytest.fixture(autouse=True)
def policies(monkeypatch):
    lifetime = timedelta(hours=2)
    monkeypatch.setitem(KINDS, "fixture.a", TaskKind("Web", lifetime))
    monkeypatch.setitem(KINDS, "fixture.b", TaskKind("Web", lifetime))
    monkeypatch.setitem(
        KINDS,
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
        c.execute("UPDATE tasks SET deadline_at=now(),lease_until=now() WHERE task_id='b1'")
        (expired,) = batch(expired=True)
        assert expired["state"] == "expiring"
        assert store.finish(c, expired, delay=10, error="retry cleanup")
        assert not batch(expired=True)
        c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='b1'")
        (replacement,) = batch(expired=True)
        assert not store.finish(c, expired, state="succeeded")
        assert store.finish(c, replacement, error="没有处理方")
        final = store.read_task(c, "fixture.b", "b1")
        assert (final["state"], final["last_error"]) == ("failed", "没有处理方")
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
        jobs = store.claim(c, "fixture", ["registered.kind"], expired=False, limit=2, lease_seconds=30)
        assert [(j["kind"], j["task_id"]) for j in jobs] == [("registered.kind", "due")]
        expired = store.claim(c, "fixture", ["registered.kind"], expired=True, limit=2, lease_seconds=30)
        assert [(j["kind"], j["task_id"]) for j in expired] == [("removed.kind", "expired")]


def test_skip_locked_progress_cancellation_and_commit_notifications(database_environment):
    dsn, _ = database_environment
    store.install()
    with psycopg.connect(dsn, row_factory=dict_row) as first, psycopg.connect(dsn) as second:
        with psycopg.connect(dsn, autocommit=True) as listener:
            listener.execute("LISTEN business_tasks_wake")
            delivery(first, "locked")
            assert not store.read_task(second, "fixture.delivery", "locked")
            assert not list(listener.notifies(timeout=0.1, stop_after=1))
            first.commit()
            (event,) = listener.notifies(timeout=2, stop_after=1)
            assert event.payload == schema().strip('"') + ":SocietyService"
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


def test_upgrade_unknown_rollback_history_and_nested_transaction(database_environment):
    dsn, _ = database_environment
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as c:
        s = schema()
        c.execute(f"CREATE SCHEMA {s}")
        c.execute(f"SET search_path TO {s}")
        c.execute(LEGACY)
        c.execute("""INSERT INTO tasks(kind, task_id, payload, deadline_at, next_attempt_at, state,
                    attempts, lease_owner, lease_until, last_error) VALUES
                    ('fixture.a','active','{"action":"original"}',now()+interval '1 hour',now(),
                     'running',3,'previous',now()+interval '2 minutes','old error'),
                    ('fixture.delivery','expired','{}',now(),now()+interval '5 minutes','expiring',2,NULL,NULL,'retry'),
                    ('unknown','history','{}',now(),now(),'failed',4,NULL,NULL,'historical error')""")
        original = c.execute("SELECT * FROM tasks WHERE task_id='active'").fetchone()
        with pytest.raises(ValueError, match="Undeclared"):
            migrate(c)
        assert c.execute("SELECT * FROM tasks WHERE task_id='active'").fetchone() == original
        c.execute("UPDATE tasks SET kind='fixture.b' WHERE kind='unknown'")
        with pytest.raises(RuntimeError, match="outer rollback"), c.transaction():
            migrate(c)
            raise RuntimeError("outer rollback")
        assert c.execute("SELECT * FROM tasks WHERE task_id='active'").fetchone() == original
        report = migrate(c)
        assert report["routing_requires_domain_backfill"] == {"fixture.delivery": 1}
        active = store.read_task(c, "fixture.a", "active")
        assert all(active[key] == value for key, value in original.items())
        history = store.read_task(c, "fixture.b", "history")
        assert (history["ended_at"], history["last_error"], history["attempts"]) == (
            history["next_attempt_at"],
            "historical error",
            4,
        )
        expired = store.read_task(c, "fixture.delivery", "expired")
        assert expired["state"] == "queued" and expired["next_attempt_at"] > expired["deadline_at"]
        assert (
            c.execute("SELECT owner FROM scanner WHERE owner_service='Web'").fetchone()["owner"] == "old-web"
        )
        assert c.execute("SELECT count(*) AS n FROM scanner").fetchone()["n"] == 4
        with pytest.raises(ValueError, match="missing_routing"):
            verify(c)
        c.execute("""UPDATE tasks SET subject='resident-A',payload='{"message":"m"}',
                    order_key='resident-A',merge_key='["resident-A","m"]' WHERE task_id='expired'""")
        assert verify(c)["verified"]
        assert migrate(c)["mapped"] == {}
        assert store.read_task(c, "fixture.a", "active") == active


def test_empty_database_migration_is_repeatable(database_environment):
    with psycopg.connect(database_environment[0], autocommit=True, row_factory=dict_row) as c:
        assert migrate(c)["mapped"] == {}
        assert migrate(c)["mapped"] == {}
        assert verify(c)["verified"]
        assert not store.list_tasks(c)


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
        listener.execute("LISTEN business_tasks_changed")
        delivery(writer, "withdrawn")
        writer.rollback()
        delivery(writer, "first")
        assert not list(listener.notifies(timeout=0.1, stop_after=1))
        writer.commit()
        (hint,) = listener.notifies(timeout=2, stop_after=1)
        prefix, payload = hint.payload.split(":", 1)
        assert prefix == schema().strip('"')
        assert json.loads(payload) == ["fixture.delivery", "first"]
        forward(hub, payload)
        assert messages.pop() == (
            "portal.task.changed.identity",
            {"kind": "fixture.delivery", "task_id": "first"},
        )
        delivery(writer, "new", actor="bob")
        writer.commit()
        (hint,) = listener.notifies(timeout=2, stop_after=1)
        forward(hub, hint.payload.split(":", 1)[1])
        assert messages.pop() == ("portal.gateway.reconnected", {})


def test_owner_reports_match_scope_and_attempt_before_changing_the_row(database_environment):
    """属主回报只改当前代次，保留并发写入的事实和已结束任务的历史。"""
    store.install()
    db = store.database()
    with db.transaction() as c:
        store.enqueue(c, kind="fixture.a", task_id="id", actor="owner", payload={"keep": True})
        assert store.record(c, "fixture.a", "id", actor="owner", admitted_here=True, merge={"payload": {"new": 1}})
    with db.transaction() as c:
        assert not store.record(c, "fixture.a", "id", admitted_here=True, merge={"payload": {"late": 1}})
        job = store.claim_one(c, "worker", "fixture.a", "id", owner_service="Web", lease_seconds=30)
        stale = {**job, "attempts": job["attempts"] - 1}
        assert not store.record(c, "fixture.a", "id", attempt=stale, terminal="failed")
        assert store.record(c, "fixture.a", "id", attempt=job, missing=("progress", "dispatched"),
                            merge={"progress": {"dispatched": True}})
        assert not store.record(c, "fixture.a", "id", attempt=job, missing=("progress", "dispatched"),
                                merge={"progress": {"dispatched": True}})
        assert store.record(c, "fixture.a", "id", attempt=job, terminal="succeeded",
                            remove={"payload": [("new",)]}, merge={"result_ref": {"id": "done"}})
        assert not store.record(c, "fixture.a", "id", attempt=job, terminal="failed")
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
