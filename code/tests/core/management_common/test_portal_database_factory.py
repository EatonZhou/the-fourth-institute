"""
:module: platform.data
"""
from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path

import pytest

from management_common.portal.database import _database_schema, portal_database, portal_database_url
from management_common.postgres.database import PostgresDatabase


def test_portal_database_url_is_required(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """环境没有 PORTAL_DATABASE_URL 时，数据库地址取自实例 secrets 中的 postgres.env；两者都缺少时报错"""
    from tests.support.instance_test_support import select_instance
    secrets = select_instance(monkeypatch, tmp_path / "instance").directory("secrets")
    configure_runtime(database_url=None)
    with pytest.raises(RuntimeError, match="secrets/postgres.env"):
        portal_database_url()
    secrets.mkdir()
    (secrets / "postgres.env").write_text("PORTAL_POSTGRES_POOL_SIZE=4\n")
    with pytest.raises(RuntimeError, match="postgres.env"):
        portal_database_url()


def test_every_domain_uses_the_canonical_postgresql_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """每个领域都由统一工厂创建 PostgresDatabase，schema 带命名空间前缀"""
    configure_runtime(database_namespace='case-domain')
    agent = portal_database(schema="agent")
    lineage = portal_database(schema="society")
    assert isinstance(agent, PostgresDatabase)
    assert isinstance(lineage, PostgresDatabase)
    assert agent.schema == "case_domain_agent"
    assert lineage.schema == "case_domain_society"


def test_repeated_domain_resolution_has_one_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一领域重复解析得到相同的数据库标识"""
    configure_runtime(database_namespace='same')
    first = portal_database(schema="agent")
    second = portal_database(schema="agent")
    assert first.identity == second.identity


def test_domain_pool_is_demand_driven_and_attributable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """领域连接池按需建连，空闲时不保留连接、最大 8，连接以实例名作 application_name"""
    configure_runtime(web_deployment='release')
    configure_runtime(postgres_domain_pool_size=8)
    configure_runtime(postgres_pool_max_idle_seconds=None)
    database = portal_database(schema="agent")
    assert database._min_size == 0
    assert database._max_size == 8
    assert database._max_idle == 60
    assert database._application_name.startswith("tfi:release:")
    assert len(database._application_name) <= 63


def test_domain_pool_idle_window_is_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """领域连接池的空闲回收时间可由 PORTAL_POSTGRES_POOL_MAX_IDLE_SECONDS 配置"""
    configure_runtime(postgres_pool_max_idle_seconds=float('7.5'))
    assert portal_database(schema="agent")._max_idle == 7.5


def test_namespace_is_sanitized_and_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """数据库命名空间被规整为小写下划线名称，超长时报错"""
    configure_runtime(database_namespace='Case / Alpha')
    assert _database_schema("Agent-Data") == "case_alpha_agent_data"
    configure_runtime(database_namespace='x' * 63)
    with pytest.raises(ValueError, match="too long"):
        _database_schema("agent")


def test_domain_schema_is_an_explicit_keyword() -> None:
    """portal_database 的 schema 只能以关键字参数传入"""
    with pytest.raises(TypeError):
        portal_database("agent")  # type: ignore[misc]


def test_read_worker_limits_apply_after_explicit_domain_sizes(monkeypatch):
    """Lineage 读 Worker 的连接上限覆盖显式池大小，每个池最多 2 个连接"""
    configure_runtime(society_read_worker=str('1').lower() not in {'0', 'false', 'no', 'off', ''})
    configure_runtime(postgres_domain_pool_size=int('8'))
    configure_runtime(postgres_pool_size=int('16'))
    configure_runtime(postgres_pool_max_idle_seconds=float('30'))
    for database, expected_min in ((portal_database(schema="agent"), 0),
                                   (portal_database(schema="workspace", min_size=4, max_size=8), 1)):
        assert database._min_size == expected_min
        assert database._max_size == 2
        assert database._max_idle == 30


def test_read_worker_reuses_one_bounded_pool_across_domains(monkeypatch):
    """只读进程跨领域复用有界连接池

    :importance: P1
    """
    import time

    configure_runtime(society_read_worker=str('1').lower() not in {'0', 'false', 'no', 'off', ''})
    configure_runtime(postgres_pool_max_idle_seconds=float('1'))
    from psycopg.conninfo import make_conninfo
    configure_runtime(database_url=make_conninfo(portal_database_url(), application_name="cold_reader"))
    databases = [portal_database(schema=f"projection_idle_{i}") for i in range(5)]
    try:
        for database in databases:
            with database.install_schema():
                pass
        pids = set()
        for database in databases:
            with database.read() as connection:
                row = connection.execute("SELECT pg_backend_pid(), current_schema()").fetchone()
                pids.add(row[0])
                assert row[1] == database.schema
        assert len({id(db._pool) for db in databases}) == 1
        assert len(pids) == 1
        # Hold the snapshot open so idle reclamation can only touch the
        # independently borrowed second connection.
        from management_common.postgres.admission import checkout_policy
        with checkout_policy(read_only=True), databases[0].snapshot() as outer:
            with databases[1].read() as nested:
                secondary = nested.raw
                assert secondary is not outer.raw
            deadline = time.monotonic() + 4
            while not secondary.closed and time.monotonic() < deadline:
                time.sleep(.05)
            assert secondary.closed
            assert databases[0]._pool.get_stats()["pool_size"] == 1
            with databases[1].read() as nested:
                assert nested.execute("SELECT current_schema()").fetchone()[0] == databases[1].schema
            assert outer.execute("SELECT current_schema()").fetchone()[0] == databases[0].schema
        # Reuse after idle shrinkage still resolves the correct domain.
        for database in databases:
            with database.read() as connection:
                assert connection.execute("SELECT current_schema()").fetchone()[0] == database.schema
    finally:
        for database in databases:
            database.close()


def test_shared_read_pool_preserves_transactions_and_schema_isolation(monkeypatch):
    """共享连接池保持 schema 与事务隔离"""
    from management_common.postgres.database import atomic_transaction

    configure_runtime(society_read_worker=str('1').lower() not in {'0', 'false', 'no', 'off', ''})
    a, b = [portal_database(schema=f"shared_schema_{name}") for name in ("a", "b")]
    try:
        for db in (a, b):
            with db.install_schema() as c:
                c.execute("CREATE TABLE records(value TEXT)")
                c.execute("INSERT INTO records VALUES(%s)", (db.schema,))
        with pytest.raises(RuntimeError):
            with a.transaction() as c:
                c.execute("DELETE FROM records")
                raise RuntimeError("abort")
        with a.snapshot() as c:
            assert c.execute("SELECT value FROM records").fetchone()[0] == a.schema
            with b.read() as other:
                assert other.execute("SELECT value FROM records").fetchone()[0] == b.schema
            assert c.execute("SELECT current_setting('transaction_read_only')").fetchone()[0] == "on"
        effects = []
        with pytest.raises(RuntimeError, match="atomic abort"):
            with atomic_transaction(a, b):
                for db in (a, b):
                    with db.transaction() as c:
                        c.execute("DELETE FROM records")
                        db.after_commit(lambda: effects.append("rolled back"), connection=c)
                raise RuntimeError("atomic abort")
        assert effects == []
        with atomic_transaction(a, b):
            for db in (a, b):
                with db.transaction() as c:
                    db.after_commit(lambda name=db.schema: effects.append(name), connection=c)
            assert effects == []
        assert effects == [a.schema, b.schema]
        a.close()
        with b.read() as c:
            assert c.execute("SELECT value FROM records").fetchone()[0] == b.schema
    finally:
        a.close()
        b.close()


def test_readers_wait_for_last_domain_and_process_slots_without_retry(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from psycopg.conninfo import make_conninfo
    from management_common.postgres import admission

    configure_runtime(postgres_pool_size=1)
    dsn = make_conninfo(portal_database_url(), application_name="read_admission")
    held = PostgresDatabase(dsn, schema="pool_admission", max_size=1)
    other = PostgresDatabase(dsn, schema="pool_other", max_size=1)
    waiting = {key: Event() for key in ("domain_limit", "process_limit")}
    original = admission.wait_for_read

    def signal(wait, stage, timeout):
        if stage in waiting:
            assert timeout is None
            waiting[stage].set()
        return original(wait, stage, timeout)

    def read(owner):
        with admission.checkout_policy(read_only=True), owner.read() as connection:
            return connection.execute("SELECT 1").fetchone()[0]

    monkeypatch.setattr(admission, "wait_for_read", signal)
    try:
        with ThreadPoolExecutor(2) as executor:
            with held.read():
                jobs = [executor.submit(read, owner) for owner in (held, other)]
                assert all(event.wait(2) for event in waiting.values())
                assert not any(job.done() for job in jobs)
            assert [job.result(timeout=2) for job in jobs] == [1, 1]
    finally:
        held.close()
        other.close()


@pytest.mark.parametrize("minimum", [0, 1])
def test_read_cold_pool_claims_free_capacity_without_joining_driver_queue(monkeypatch, minimum):
    import threading
    from psycopg.conninfo import make_conninfo
    from management_common.postgres.admission import checkout_policy
    from management_common.postgres.connections import PhysicalConnection, PortalConnectionPool

    configure_runtime(postgres_pool_size=1)
    dsn = make_conninfo(portal_database_url(), application_name=f"cold_read_{minimum}")
    db = PostgresDatabase(dsn, schema="cold_read", min_size=minimum, max_size=1)
    entered, release = threading.Event(), threading.Event()
    connect = PhysicalConnection.connect

    def gated_connect(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return connect(*args, **kwargs)

    def read():
        with checkout_policy(read_only=True), db.read() as conn:
            return conn.execute("SELECT 1").fetchone()[0]

    monkeypatch.setattr(PhysicalConnection, "connect", staticmethod(gated_connect))
    monkeypatch.setattr(PortalConnectionPool, "wait",
                        lambda *a, **kw: pytest.fail("cold read joined minimum-size warmup"))
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as worker:
            first = worker.submit(read)
            try:
                assert entered.wait(2)
                second = worker.submit(read)
                assert not second.done()
            finally:
                release.set()
            assert first.result(timeout=2) == second.result(timeout=2) == 1
            # Occupy a physical connection outside the owner's admission counters.
            with db._pool.connection():
                third = worker.submit(read)
                assert not third.done()
            assert third.result(timeout=2) == 1
        assert db._pool.get_stats().get("requests_queued", 0) == 0
    finally:
        release.set()
        db.close()


def test_failed_read_connection_wakes_an_already_queued_checkout(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import psycopg
    from management_common.postgres.admission import checkout_policy
    from management_common.postgres.connections import PortalConnectionPool

    with PortalConnectionPool(portal_database_url(), min_size=0, max_size=1) as pool:
        started, release, queued = Event(), Event(), Event()
        connect = pool._connect

        def fail_first(timeout=None):
            if not started.is_set():
                started.set()
                assert release.wait(2)
                raise psycopg.OperationalError("first connection failed")
            return connect(timeout)

        grow = pool._maybe_grow_pool
        def observe_growth():
            if pool._waiting:
                queued.set()
            return grow()

        def read():
            with checkout_policy(read_only=True), pool.ready_connection():
                pytest.fail("first connection should fail")

        def queued_checkout():
            with pool.connection(timeout=2) as conn:
                return conn.execute("SELECT 1").fetchone()[0]

        monkeypatch.setattr(pool, "_connect", fail_first)
        monkeypatch.setattr(pool, "_maybe_grow_pool", observe_growth)
        with ThreadPoolExecutor(2) as workers:
            first = workers.submit(read)
            assert started.wait(2)
            waiting = workers.submit(queued_checkout)
            try:
                assert queued.wait(2)
            finally:
                release.set()
            with pytest.raises(psycopg.OperationalError, match="first connection failed"):
                first.result()
            assert waiting.result() == 1


@pytest.mark.parametrize("reader, connections, minimum, retained", [
    (True, 2, 0, 1),
    (False, 8, 0, 2),
    (False, 8, 3, 3),
])
def test_pool_shrinks_only_capacity_spare_for_a_full_window(reader, connections, minimum, retained):
    """连续突发复用已建连接，负载回落后按空闲容量收缩，保留热连接和显式最小值。"""
    from contextlib import ExitStack
    from psycopg.conninfo import make_conninfo
    from management_common.postgres.admission import checkout_policy

    configure_runtime(society_read_worker=reader, postgres_pool_max_idle_seconds=None)
    dsn = make_conninfo(portal_database_url(), application_name="peak_capacity")
    owners = [PostgresDatabase(dsn, schema=f"peak_{i}", min_size=minimum if i == 0 else 0)
              for i in range(connections)]

    def burst():
        with ExitStack() as stack:
            sessions = [stack.enter_context(db.read()) for db in owners]
            return {c.execute("SELECT pg_backend_pid()").fetchone()[0] for c in sessions}

    try:
        with checkout_policy(read_only=reader):
            initial = burst()
            assert len(initial) == connections
            pool = owners[0]._pool
            # Drive consecutive maintenance windows without sleeping for
            # the production idle interval.
            pool._shrink_pool()
            assert burst() == initial
            pool._shrink_pool()
            assert pool.get_stats()["pool_size"] == connections
            # Even if serial requests use every profile, peak demand is one.
            for db in owners:
                with db.read() as c:
                    assert c.execute("SELECT pg_backend_pid()").fetchone()[0] in initial
            pool._shrink_pool()
            assert pool.get_stats()["pool_size"] == retained
            assert len(burst()) == connections
    finally:
        for db in owners:
            db.close()


def test_default_pool_reclaims_a_connection_burst_without_capping_concurrency(monkeypatch):
    """默认连接池允许 8 个并发连接，突发结束后回收空闲连接"""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    configure_runtime(society_read_worker=False)
    configure_runtime(postgres_pool_max_idle_seconds=1.0)
    from psycopg.conninfo import make_conninfo
    # Pool idle policy is selected at process startup, before any domain checkout.
    dsn = make_conninfo(portal_database_url(), application_name="burst_idle")
    database = PostgresDatabase(dsn, schema="pool_burst", max_size=8)
    barrier = threading.Barrier(8, timeout=10)

    def query():
        with database.read() as connection:
            value = connection.execute("SELECT 1").fetchone()[0]
            barrier.wait()
            return value, connection.raw

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: query(), range(8)))
        assert [value for value, _ in results] == [1] * 8
        deadline = time.monotonic() + 5
        while not all(raw.closed for _, raw in results) and time.monotonic() < deadline:
            time.sleep(.05)
        assert all(raw.closed for _, raw in results)
        assert database._pool.get_stats()["pool_size"] == 0
        with database.read() as connection:
            assert connection.execute("SELECT 2").fetchone()[0] == 2
    finally:
        database.close()


@pytest.mark.parametrize("scope", ["owner", "process"])
def test_close_drains_idle_advisory_sessions_without_interrupting_held_locks(scope):
    """关闭数据库或进程池时回收空闲会话，仍持锁的调用释放后退出，随后可重新使用。"""
    from management_common.postgres.database import close_all_database_pools

    owner = portal_database(schema="advisory_owner")
    peer = portal_database(schema="advisory_peer")
    close = owner.close if scope == "owner" else close_all_database_pools
    def lock_pid(key):
        with peer.read() as c:
            return c.execute("SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=%s AND granted", (key,)).fetchone()[0]

    def connected(pid):
        with peer.read() as c:
            return c.execute("SELECT EXISTS (SELECT FROM pg_stat_activity WHERE pid=%s)", (pid,)).fetchone()[0]

    import time
    with owner.advisory_lock(1):
        active = lock_pid(1)
        with owner.advisory_lock(2):
            idle = lock_pid(2)
        close()
        with peer.advisory_lock(1, blocking=False) as acquired:
            assert not acquired
        assert connected(active)
    deadline = time.monotonic() + 3
    while any(connected(pid) for pid in (idle, active)) and time.monotonic() < deadline:
        time.sleep(.02)
    assert not any(connected(pid) for pid in (idle, active))
    with owner.advisory_lock(1, blocking=False) as acquired:
        assert acquired
    owner.close()
    peer.close()


def test_advisory_cache_caps_idle_sessions_across_owners_and_expires_without_traffic(monkeypatch):
    import time
    from contextlib import ExitStack
    from management_common.postgres import advisory_sessions

    advisory_sessions.clear_idle_sessions()
    monkeypatch.setattr(advisory_sessions, '_REUSE_SECONDS', 1.0)
    owners = [portal_database(schema=f"locks_{i}") for i in range(5)]
    observer = owners[0]
    def count_sessions(pids):
        with observer.read() as c:
            return c.execute("SELECT count(*) FROM pg_stat_activity WHERE pid=ANY(%s)", (pids,)).fetchone()[0]

    try:
        with ExitStack() as stack:
            for i, owner in enumerate(owners):
                assert stack.enter_context(owner.advisory_lock(1234500 + i))
            with observer.read() as c:
                pids = [r[0] for r in c.execute(
                    "SELECT pid FROM pg_locks WHERE locktype='advisory' AND granted AND objid BETWEEN 1234500 AND 1234504"
                ).fetchall()]
            assert len(set(pids)) == 5
        deadline = time.monotonic() + .6
        while count_sessions(pids) > 2 and time.monotonic() < deadline:
            time.sleep(.01)
        assert count_sessions(pids) == 2
        with owners[0].advisory_lock(1234500):
            deadline = time.monotonic() + 4
            while count_sessions(pids) > 1 and time.monotonic() < deadline:
                time.sleep(.03)
            assert count_sessions(pids) == 1
            with owners[1].advisory_lock(1234500, blocking=False) as acquired:
                assert not acquired
        deadline = time.monotonic() + 4
        while count_sessions(pids) and time.monotonic() < deadline:
            time.sleep(.03)
        assert count_sessions(pids) == 0
    finally:
        for owner in owners:
            owner.close()


def test_ephemeral_pool_owners_release_their_reference(monkeypatch):
    import gc
    from management_common.postgres.database import pool_diagnostics

    from psycopg.conninfo import make_conninfo
    dsn = make_conninfo(portal_database_url(), application_name="test_pool_lifetime")
    owner = PostgresDatabase(dsn, schema="ephemeral")
    def references():
        return sum(p["owners"] for p in pool_diagnostics()["pools"])

    gc.collect()
    initial = references()

    with owner.read() as c:
        pid = c.execute("SELECT pg_backend_pid()").fetchone()[0]
    for _ in range(3):
        with PostgresDatabase(dsn, schema="ephemeral").read() as c:
            assert c.execute("SELECT pg_backend_pid()").fetchone()[0] == pid
    gc.collect()
    assert references() == initial + 1
    owner.close()
    assert references() == initial
    with PostgresDatabase(dsn, schema="ephemeral").read() as c:
        assert c.execute("SELECT 1").fetchone()[0] == 1
    gc.collect()
    assert references() == initial

    # A new psycopg worker may drop the last reference to an unrelated owner
    # before Thread.start() has returned to the thread constructing its pool.
    import threading
    from management_common.postgres import database

    pending = [PostgresDatabase(dsn, schema="retiring_pool")]
    with pending[0].read() as c:
        assert c.execute("SELECT 1").fetchone()[0] == 1
    psycopg, rows, make_pool = database._postgres_modules()
    def start_pool(**kwargs):
        worker = threading.Thread(target=pending.clear)
        worker.start()
        worker.join(5)
        assert not worker.is_alive(), "finalizer blocked during pool startup"
        return make_pool(**kwargs)

    monkeypatch.setattr(database, "_postgres_modules", lambda: (psycopg, rows, start_pool))
    with PostgresDatabase(make_conninfo(dsn, application_name="starting"), schema="starting_pool").read() as c:
        assert c.execute("SELECT 1").fetchone()[0] == 1

def test_reads_use_autocommit_and_inherit_write_transactions():
    database = portal_database(schema="read_boundaries")
    with database.install_schema() as connection:
        connection.execute("CREATE TABLE items (value integer)")
    for read in (database.read, database.read_current):
        with read() as connection:
            assert connection.execute("SELECT count(*) FROM items").fetchone()[0] == 0
            assert not connection.in_transaction
        with pytest.raises(RuntimeError, match="rollback"):
            with database.transaction() as writer:
                writer.execute("INSERT INTO items VALUES (1)")
                with read() as reader:
                    assert reader.execute("SELECT value FROM items").fetchone()[0] == 1
                    assert reader.in_transaction
                raise RuntimeError("rollback")
    database.close()


@pytest.mark.parametrize("stage", ["pool_lock", "domain_limit", "process_limit", "physical_slot"])
def test_transient_read_contention_resumes_without_replaying_work(monkeypatch, stage):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import sleep
    from psycopg.conninfo import make_conninfo
    from management_common.postgres import admission, connections

    configure_runtime(postgres_pool_size=1)
    dsn = make_conninfo(portal_database_url(), application_name="short_contention_" + stage)
    db = PostgresDatabase(dsn, schema="short_contention", max_size=1)
    entered = Event()
    calls = []
    original_wait = admission.wait_for_read

    def signal(wait, reason, timeout):
        if reason == stage:
            entered.set()
        return original_wait(wait, reason, timeout)

    monkeypatch.setattr(admission, "wait_for_read", signal)
    monkeypatch.setattr(connections, "wait_for_read", signal)

    def read():
        with admission.checkout_policy(read_only=True), db.read() as connection:
            calls.append("query")
            return connection.execute("SELECT 42").fetchone()[0]

    try:
        with db.read():
            pass
        _, pool, domain, process = db._checkout_resources
        hold = {"pool_lock": pool._lock, "domain_limit": domain, "process_limit": process,
                "physical_slot": pool.connection()}[stage]
        key = stage + "_resumed"
        previous = admission.read_diagnostics().get(key, 0)
        with ThreadPoolExecutor(max_workers=1) as worker:
            with hold:
                # Ordinary setup and the holder may themselves queue during pool startup.
                queued = pool.get_stats().get("requests_queued", 0)
                future = worker.submit(read)
                assert entered.wait(2), stage
                # The request must still be waiting after the former 75 ms cutoff.
                sleep(.15)
                assert not future.done()
            assert future.result(timeout=2) == 42
        assert calls == ["query"]
        assert admission.read_diagnostics()[key] > previous
        assert pool.get_stats().get("requests_queued", 0) == queued
    finally:
        db.close()


def test_explicit_checkout_timeout_is_still_honored():
    from threading import Semaphore
    from management_common.postgres import admission
    from management_common.operation.errors import OperationError

    with admission.checkout_policy(read_only=True):
        with pytest.raises(OperationError) as failure:
            with admission.permit(Semaphore(0), stage="process_limit", timeout=0):
                pytest.fail("permit unavailable")
        assert failure.value.details["read_stage"] == "process_limit"
        assert failure.value.commit_state == "not_committed"


def test_pool_close_wakes_waiter_even_before_borrower_returns(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from management_common.operation.errors import OperationError
    from management_common.postgres import admission, connections

    waiting = Event()
    original = connections.wait_for_read

    def signal(wait, stage, timeout):
        if stage == "physical_slot":
            waiting.set()
        return original(wait, stage, timeout)

    monkeypatch.setattr(connections, "wait_for_read", signal)
    with connections.PortalConnectionPool(portal_database_url(), min_size=0, max_size=1) as pool:
        def read():
            with admission.checkout_policy(read_only=True), pool.ready_connection():
                pytest.fail("closed pool issued a connection")

        with ThreadPoolExecutor(1) as worker:
            with pool.connection():
                future = worker.submit(read)
                assert waiting.wait(2)
                pool.close()
                with pytest.raises(OperationError) as failure:
                    future.result(timeout=2)
                assert failure.value.details["read_stage"] == "pool_closed"


def test_closed_pool_stops_admission_without_waiting_for_a_leaked_slot(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from psycopg.conninfo import make_conninfo
    from management_common.operation.errors import OperationError
    from management_common.postgres import admission

    dsn = make_conninfo(portal_database_url(), application_name="read_shutdown")
    db = PostgresDatabase(dsn, schema="read_shutdown", max_size=1)
    waiting = Event()
    original = admission.wait_for_read

    def signal(wait, stage, timeout):
        if stage == "domain_limit":
            waiting.set()
        return original(wait, stage, timeout)

    def read():
        with admission.checkout_policy(read_only=True), db.read():
            pytest.fail("a stopped pool must not admit new readers")

    monkeypatch.setattr(admission, "wait_for_read", signal)
    try:
        with ThreadPoolExecutor(1) as worker:
            with db.read():
                future = worker.submit(read)
                assert waiting.wait(2)
                db._pool.close()
                with pytest.raises(OperationError) as error:
                    future.result(timeout=3)
                assert error.value.details["read_stage"] == "pool_closed"
    finally:
        db.close()
