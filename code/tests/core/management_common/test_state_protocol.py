"""State changes become visible after commit, including in spawned read workers."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
import multiprocessing
import select
import time

import psycopg
import pytest
from management_common.portal.database import _database_schema, portal_database_url
from management_common.postgres_notifications import listen, notifications
from management_common.state.notifications import bind_read_worker, generations
from management_common.state.registry import Notification, StateDeclaration, Table, install_notifications
from management_common.state.audit import catalog_report
from management_common.tasks import store
from tests.support import feature_storage_installation_support

database_environment = feature_storage_installation_support.database_environment


def test_subscription_handles_high_socket_numbers():
    import socket
    from management_common.state.notifications import _Subscription

    fcntl = pytest.importorskip("fcntl")
    resource = pytest.importorskip("resource")
    if resource.getrlimit(resource.RLIMIT_NOFILE)[0] <= 1024:
        pytest.skip("requires room for a high descriptor")
    feed = _Subscription()
    try:
        high = socket.socket(fileno=fcntl.fcntl(feed, fcntl.F_DUPFD, 1024))
        feed._reader.close()
        feed._reader = high
        assert list(feed.notifies(timeout=0)) == []
        feed.push("one")
        feed.push("two")
        assert list(feed.notifies(timeout=0, stop_after=1)) == ["one"]
        assert list(feed.notifies(timeout=0)) == ["two"]
        assert list(feed.notifies(timeout=0)) == []
        feed.fail("interrupted")
        with pytest.raises(psycopg.OperationalError, match="interrupted"):
            list(feed.notifies(timeout=0))
    finally:
        feed.close()


def _current(snapshot):
    return generations().current(snapshot)


def _until(read):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        if result := read():
            return result
        time.sleep(.01)
    raise AssertionError("State listener did not reach expected generation")


def test_shared_listen_commit_wildcard_and_key_changes(database_environment):
    dsn = portal_database_url()
    schema = _database_schema("notify_test")
    rule = Notification("notify_test.entries", "entry", "id", ("value",), "revision")
    declaration = StateDeclaration("Web", (Table(rule.table, "business", "keep"),), notifications=(rule,))
    clock = generations(dsn)
    with psycopg.connect(dsn) as c, ExitStack() as stack:
        c.execute(f'CREATE SCHEMA "{schema}"')
        c.execute(f'CREATE TABLE "{schema}".entries (id text,value int,revision int,irrelevant int)')
        install_notifications(c, (declaration,))
        c.commit()
        key = schema + ":entry:abc"
        feed = stack.enter_context(listen(dsn, "tfi_changes"))
        other = stack.enter_context(listen(dsn, "another_channel"))
        assert c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                         "AND application_name='portal-state-listener'").fetchone()[0] == 1
        stamp = _until(lambda: clock.snapshot(key))
        for rollback in [True, False]:
            c.execute(f'INSERT INTO "{schema}".entries VALUES (%s,1,1,0)', ("abc",))
            assert not select.select([feed], [], [], .05)[0]
            if rollback:
                c.rollback()
                assert clock.current(stamp)
            else:
                c.commit()
        with notifications(feed, timeout=2, stop_after=1) as received:
            assert next(received).payload == key + ":1"
        assert not clock.current(stamp)
        assert not select.select([other], [], [], 0)[0]
        stamp = clock.snapshot(key)
        c.execute(f'UPDATE "{schema}".entries SET irrelevant=4')
        c.commit()
        assert not select.select([feed], [], [], .05)[0]
        assert clock.current(stamp)
        worker = stack.enter_context(ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                       initializer=bind_read_worker, initargs=(clock,)))
        assert worker.submit(_current, stamp).result(timeout=10)
        c.execute(f'UPDATE "{schema}".entries SET id=repeat(\'x\',8000)')
        c.commit()
        _until(lambda: not clock.current(stamp))
        assert not worker.submit(_current, stamp).result(timeout=3)
        assert not catalog_report(c, (declaration,))["missing_notification_triggers"]


def test_listener_loss_requires_fresh_snapshot(database_environment):
    dsn = portal_database_url()
    clock = generations(dsn)
    with psycopg.connect(dsn, autocommit=True) as c, listen(dsn, "tfi_changes") as feed:
        stamp = _until(lambda: clock.snapshot("fixture:test:item"))
        assert c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                         "WHERE datname=current_database() AND application_name='portal-state-listener'").fetchone()[0]
        _until(lambda: not clock.current(stamp))
        with pytest.raises(psycopg.OperationalError), notifications(feed, timeout=2) as events:
            next(events)
        _until(lambda: clock.snapshot("fixture:test:item"))
        assert not clock.current(stamp)


def test_timed_session_lock(database_environment):
    db = store.database()
    with db.advisory_lock(9817, yield_session=True) as session:
        assert session.execute("SELECT 1").fetchone()[0] == 1
        with db.advisory_lock(9817, timeout=.05) as acquired:
            assert not acquired
    with db.advisory_lock(9817, blocking=False) as acquired:
        assert acquired


def test_read_through_cache_resamples_if_changed_during_load():
    from management_common.state.notifications import GenerationCache, GenerationClock
    clock = GenerationClock()
    clock._healthy()
    cache = GenerationCache(max_entries=2)
    keys = ("s:resident:a", "s:family:b")
    def fetch(changed=False):
        if changed:
            clock._receive(keys[1])
        return object()
    def read(load=fetch, **kwargs):
        return cache.read("a", keys, load, clock=clock, **kwargs)
    assert read(lambda: fetch(changed=True)) is not read()
    initial = read()
    assert read() is initial
    assert read(in_transaction=True) is not initial
    clock._receive("s:family:*")
    assert read() is not initial
    clock._reset()
    assert read() is not read()


class _ExplainClaim:
    def __init__(self, connection):
        self.connection = connection
        self.nodes = []

    def execute(self, statement, params=()):
        # EXPLAIN ANALYZE runs the claim. Undo its leases and cursor before
        # exercising the real statement on the same input.
        c = self.connection
        c.execute("SAVEPOINT claim_plan")
        plan = c.execute("EXPLAIN (ANALYZE,FORMAT JSON) " + statement, params).fetchone()[0][0]["Plan"]
        c.execute("ROLLBACK TO SAVEPOINT claim_plan")
        c.execute("RELEASE SAVEPOINT claim_plan")
        pending = [plan]
        while pending:
            node = pending.pop()
            self.nodes.append(node)
            pending.extend(node.get("Plans", ()))
        return c.execute(statement, params)


def test_scanner_indexes_future_retention_tasks_outside_due_range(database_environment):
    store.install()
    db = store.database()
    with db.transaction() as c:
        c.execute("""INSERT INTO tasks(kind,task_id,owner_service,payload,deadline_at,next_attempt_at)
                     SELECT 'script.retention',i::text,'SocietyService','{}',now()+interval '61 days',
                            now()+interval '30 days' FROM generate_series(1,5400) i""")
        c.execute("UPDATE tasks SET next_attempt_at=now() WHERE task_id='1'")
        c.execute("ANALYZE tasks")
        probe = _ExplainClaim(c)
        jobs = store.claim(probe, "fixture", ["script.retention"], expired=False,
                           limit=1, lease_seconds=30, owner_service="SocietyService")
        assert [job["task_id"] for job in jobs] == ["1"]
        assert any(node.get("Index Name") == "tasks_owner_due" and node["Actual Rows"] == 1
                   and "COALESCE" in node["Index Cond"] for node in probe.nodes)


def test_batch_claim_does_not_scan_task_history_while_locking_heads(database_environment):
    store.install()
    with store.database().transaction() as c:
        c.execute("""INSERT INTO tasks(kind,task_id,owner_service,payload,deadline_at,state,ended_at)
                     SELECT 'delivery',i::text,'SocietyService','{}',now(),'succeeded',now()
                     FROM generate_series(1,30000) i""")
        c.execute("""INSERT INTO tasks(kind,task_id,owner_service,payload,deadline_at,order_key,created_at)
                     SELECT 'delivery','queued-'||i,'SocietyService','{}',now()+interval '1 hour',
                            'stream-'||mod(i,3),now()+i*interval '1 microsecond'
                     FROM generate_series(1,500) i""")
        c.execute("ANALYZE tasks")
        probe = _ExplainClaim(c)
        jobs = store.claim(probe, "fixture", ["delivery"], expired=False,
                           limit=8, lease_seconds=30, owner_service="SocietyService")
        assert {job["task_id"] for job in jobs} == {"queued-1", "queued-2", "queued-3"}
        for node in probe.nodes:
            if node.get("Relation Name") == "tasks":
                assert node["Actual Rows"] + node.get("Rows Removed by Filter", 0) <= 500, node


def test_periodic_version_read_detects_missing_notification(database_environment, monkeypatch):
    from management_common.state import notifications as state
    from psycopg.conninfo import make_conninfo
    # A distinct connection profile gives this isolated database namespace its own listener.
    dsn = make_conninfo(portal_database_url(), application_name="version-reconciliation")
    schema = _database_schema("portal_identity")
    monkeypatch.setattr(state, "RECONCILE_SECONDS", .5)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(f'CREATE SCHEMA "{schema}"')
        c.execute(f'CREATE TABLE "{schema}".account_revision(revision int)')
        c.execute(f'INSERT INTO "{schema}".account_revision VALUES (1)')
        clock = generations(dsn)
        stamp = _until(lambda: clock.snapshot(schema + ":accounts:*"))
        c.execute(f'UPDATE "{schema}".account_revision SET revision=2')
        _until(lambda: clock.snapshot(schema + ":accounts:*").epoch != stamp.epoch if clock.available else False)


def test_audit_pairs_source_candidates_with_catalog_facts(database_environment):
    from management_common.state.audit import source_report
    from management_common.state.registry import DerivedRows, ObjectKind
    dsn = portal_database_url()
    schema = _database_schema("audit_test")
    deleted_schema = _database_schema("resource_registry")
    main = "audit_test.objects"
    child = "audit_test.notes"
    obj = ObjectKind("sample", main, derived=(DerivedRows(child, "object_id"),))
    decl = StateDeclaration("audit_fixture", (Table(main, "business", "keep"), Table(child, "runtime", "clear")),
                            objects=(obj,), notifications=(Notification(main, "object", "id"),))
    class Sources:
        def product_files(self):
            return ["reader.py"]
        def read(self, path):
            return 'conn.execute("UPDATE tasks SET state=%s")\ntime.sleep(1)\n'
    with psycopg.connect(dsn) as c:
        c.execute(f'CREATE SCHEMA "{schema}"')
        c.execute(f'CREATE SCHEMA "{deleted_schema}"')
        c.execute(f'CREATE TABLE "{schema}".objects(id text PRIMARY KEY)')
        c.execute(f'CREATE TABLE "{schema}".notes(object_id text REFERENCES "{schema}".objects)')
        c.execute(f'CREATE TABLE "{deleted_schema}".deleted_identities(kind text,resource_id text)')
        c.execute(f"INSERT INTO {schema}.objects VALUES ('x')")
        c.execute(f"INSERT INTO {schema}.notes VALUES ('x')")
        c.execute(f"INSERT INTO {deleted_schema}.deleted_identities VALUES ('sample','x')")
        report = catalog_report(c, (decl,))
        assert report["deleted_object_derived_rows"] == {"sample/audit_test.notes": 1}
        assert any(source == schema+".notes" and target == schema+".objects"
                   for source,target,_,_ in report["foreign_keys_for_review"])
        assert len(report["missing_notification_triggers"]) == 2
        source = source_report(Sources(), (decl,))
        assert source["direct_write_candidates"] == [("reader.py",1,"tasks")]
        assert source["polling_candidates"] == ["reader.py"]


def test_product_task_writes_go_through_the_store():
    """运行代码里经别名、动态表名和跨行字符串写任务也必须走公共存储。"""
    from pathlib import Path
    from management_common.state.task_write_audit import task_write_lines
    from scripts.check_portal_architecture import CORE_PACKAGES

    sample = '''def write(c):
    rows = f'"{schema()}"."tasks"'
    c.execute(f"DELETE FROM {rows} WHERE task_id=%s")
    c.execute(f"UPDATE {adapter.relation()} SET next_attempt_at=now() "
              "WHERE kind=%s AND subject=%s")
    c.execute('UPDATE ONLY "business_tasks"."tasks" SET progress=%s')
def other(c):
    rows = "unrelated"
    c.execute(f"UPDATE {rows} SET title=%s")
'''
    assert task_write_lines(sample, python=True) == [3, 4, 6]
    assert task_write_lines('COPY "tasks" (kind, task_id) FROM STDIN;\nCOPY "tasks" TO STDOUT;', python=False) == [1]
    root = Path(__file__).resolve().parents[3]
    findings = []
    for package in CORE_PACKAGES:
        for path in (root / package).rglob("*"):
            if path.suffix not in (".py", ".sql") or not path.is_file():
                continue
            if path.relative_to(root).as_posix() in ("management_common/tasks/store.py", "management_common/tasks/schema.py"):
                continue
            findings.extend((str(path.relative_to(root)), line) for line in
                            task_write_lines(path.read_text(), python=path.suffix == ".py"))
    assert not findings, findings


def test_listener_shutdown_respects_process_owner():
    import os
    from management_common.state import notifications as state

    listener = state._Listener("unused", start=False)
    listener.thread = state.threading.Thread(target=listener.stopping.wait, args=(5,), daemon=True)
    listener.thread.start()
    state._shutdown_listener(listener, os.getpid() + 1)
    assert not listener.stopping.is_set()
    state._shutdown_listener(listener, os.getpid())
    assert not listener.thread.is_alive()
