"""WALL schedules, reading state and cleanup."""
import psycopg
import pytest
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.state import deletions, reads
from management_common.tasks import schema
from management_portal.features.wall import cleanup_tasks, store
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


def test_schedule_notification_after_commit_and_actor_scoped_board(configured, monkeypatch):
    from management_common.postgres_notifications import listen, notifications
    from management_common.state.notifications import CHANNEL
    from management_portal.features.wall import backend

    store.install()
    wall = _database_schema("portal_wall")
    ui = _database_schema("portal_ui")
    with psycopg.connect(configured.database_url) as c:
        c.execute(f"CREATE SCHEMA {ui}")
        c.execute(f"SET LOCAL search_path={ui}")
        c.execute(reads.DDL)
    calls = []
    monkeypatch.setattr(backend, "action", lambda request, actor: calls.append((request, actor)))
    with listen(configured.database_url, CHANNEL) as sub:
        with psycopg.connect(configured.database_url) as writer:
            writer.execute(f"""INSERT INTO {wall}.wall_projects(id,automation)
                           VALUES('p','{{"enabled":true,"actor":"Alice","interval_minutes":10}}')""")
        with notifications(sub, timeout=3) as events:
            assert any(n.payload.startswith(wall + ":wall_schedule:p") for n in events)
    assert backend._tick() > backend.time.time()
    backend._tick()
    assert len(calls) == 1 and calls[0][1] == "Alice"
    points = [{"id": "a", "content": "one"}, {"id": "b", "content": "two"}]
    baseline = backend._reading("p", "Alice", points)
    with store.database().transaction() as c:
        reads.set_entry(c, "ALICE", "wall:p", "reviews", "b", baseline["reads"]["b"])
    assert backend._reading("p", "Alice", points[:1], prune=False)["reviews"]
    pruned = backend._reading("p", "alice", points[:1])
    assert set(pruned["reads"]) == {"a"} and not pruned["reviews"]
    assert backend._reading("p", "Bob") == {}


def test_cleanup_retry_and_scope_receipt(configured, tmp_path, monkeypatch):
    from management_portal.features.wall import backend, fixture_lifecycle, residents
    from management_common.tasks.store import read_task
    from types import SimpleNamespace

    wall = _database_schema("portal_wall")
    life = _database_schema("resource_lifecycle")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as c:
        for name in (wall, life, _database_schema("resource_registry"), _database_schema("business_tasks")):
            c.execute(f"CREATE SCHEMA {name}")
        c.execute(f"SET LOCAL search_path={wall}")
        c.execute(store.DDL)
        schema.install_schema(c)
        deletions.initialize(c)
        c.execute(f"CREATE TABLE {life}.allocations(resource_id text PRIMARY KEY,scope_id text,released boolean)")
        c.execute(f"INSERT INTO {life}.allocations VALUES('fixture','scope',false)")
        c.execute("INSERT INTO wall_projects(id,title) VALUES('p','Example')")
        key = cleanup_tasks.enqueue(c, "p", "block", "Alice", ["resident_A"])
        cleanup_tasks.mark(c, key, "removed")
        job = read_task(c, cleanup_tasks.KIND, key)
        assert job["progress"]["removed"] and job["payload"]["resident_ids"] == ["resident_A"]
        fixture_lifecycle.record_removal(c, "fixture", "parent", "admin", "orphan_shared_admin")
        proof = deletions.get(c, "wall", "fixture")
        assert proof["owner_id"] == "scope" and proof["deleted_by"] == "admin"
    releases = []
    monkeypatch.setattr(backend, "WALL_LOCK_ROOT", tmp_path)
    monkeypatch.setattr(backend, "get_portal_access_store", lambda: SimpleNamespace(is_active=lambda _: True))
    def release(record, actor, state, *, blocks):
        releases.append((actor, blocks))
        return {"resident_A"}
    monkeypatch.setattr(residents, "release", release)
    assert backend._run_cleanup(key, job["payload"]) is None
    assert backend._run_cleanup(key, job["payload"]) is None
    assert releases == [("Alice", {"block"})]


def test_baseline_and_pruning_serialize_with_block_updates(configured, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic
    from management_portal.features.wall import backend

    store.install()
    ui = _database_schema("portal_ui")
    with psycopg.connect(configured.database_url) as c:
        c.execute(f"CREATE SCHEMA {ui}")
        c.execute(f"SET LOCAL search_path={ui}")
        c.execute(reads.DDL)
    points = [{"id": "kept", "content": "one"}]
    key = "wall:portal"
    original_merge = reads.merge_data
    for first in (True, False):
        started = Event()
        with psycopg.connect(configured.database_url, row_factory=dict_row) as writer:
            if not first:
                reads.set_entry(writer, "alice", key, "reads", "removed", "obsolete")
                writer.commit()
            def update():
                started.set()
                reads.set_entry(writer, "ALICE", key, "reads", "kept", "new")
                writer.commit()
            with ThreadPoolExecutor(1) as pool:
                def merge(conn, actor, obj, data):
                    result = pool.submit(update)
                    assert started.wait(3)
                    deadline = monotonic() + 3
                    while monotonic() < deadline:
                        if conn.execute("SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s)) AS blocked",
                                        (writer.info.backend_pid,)).fetchone()["blocked"]:
                            break
                        assert not result.done(), "mark was admitted before whole-map maintenance"
                    else:
                        pytest.fail("No row lock held during maintenance")
                    original_merge(conn, actor, obj, data)
                monkeypatch.setattr(reads, "merge_data", merge)
                backend._reading("portal", "Alice", points)
            assert reads.read_data(writer, "Alice", key)["reads"] == {"kept": "new"}
