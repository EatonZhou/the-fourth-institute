"""Process-wide PostgreSQL checkout boundaries.

:module: platform.data
"""
import gc
import socket
import threading

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from management_common.portal.database import portal_database_url
from management_common.postgres.admission import checkout_policy
from management_common.postgres.connections import PhysicalConnection
from management_common.postgres.database import PostgresDatabase, atomic_transaction, pooled_connection
from management_common.state import notifications
from management_portal.features.telepus import postgres as telepus


def test_connection_retries_only_transient_server_capacity(monkeypatch):
    """仅连接握手期间短暂达到连接上限才有限重试。"""
    from unittest.mock import Mock
    from management_common.postgres import connections

    busy = psycopg.OperationalError("FATAL: sorry, too many clients already")
    connected = object()
    attempt = Mock(side_effect=[busy, connected, psycopg.OperationalError("invalid credentials")])
    monkeypatch.setattr(psycopg.Connection, "connect", attempt)
    monkeypatch.setattr(connections.time, "sleep", lambda delay: None)
    assert PhysicalConnection.connect() is connected
    with pytest.raises(psycopg.OperationalError, match="invalid credentials"):
        PhysicalConnection.connect()
    assert attempt.call_count == 3
    refused = Mock(side_effect=busy)
    monkeypatch.setattr(psycopg.Connection, "connect", refused)
    with pytest.raises(psycopg.OperationalError, match="too many clients"):
        PhysicalConnection.connect()
    assert refused.call_count == 4


@pytest.fixture
def domains(request):
    dsn = make_conninfo(portal_database_url(), application_name=request.node.name)
    a, b = (PostgresDatabase(dsn, schema=s, max_size=1) for s in ("pg_catalog", "public"))
    try:
        yield a, b
    finally:
        a.close()
        b.close()


@pytest.fixture
def driver_calls(monkeypatch):
    calls = []
    execute = PhysicalConnection.execute

    def measured(connection, *args, **kwargs):
        calls.append(connection)
        return execute(connection, *args, **kwargs)

    monkeypatch.setattr(PhysicalConnection, "execute", measured)
    return calls


def test_idle_sessions_keep_domain_settings_across_reads_and_snapshots(domains, driver_calls):
    a, b = domains
    with a.read() as first, b.read() as second:
        assert first.raw is not second.raw
    driver_calls.clear()
    with checkout_policy(read_only=True), b.read() as c:
        assert c.raw is second.raw
        assert c.execute("SELECT current_schema()").fetchone()[0] == "public"
    for snapshot in (a.snapshot, a.readonly_snapshot):
        with snapshot() as c:
            assert c.raw is first.raw
            row = c.execute(
                "SELECT current_schema(), current_setting('transaction_isolation'), "
                "current_setting('transaction_read_only'), current_setting('TimeZone')"
            ).fetchone()
            assert tuple(row[i] for i in range(4)) == ("pg_catalog", "repeatable read", "on", "UTC")
    # Three caller queries plus the independent preview's schema existence check.
    assert driver_calls.count(second.raw) == 1
    assert driver_calls.count(first.raw) == 3


def test_atomic_session_rebinds_only_on_switch_or_invalidation(domains, driver_calls):
    a, b = domains
    with atomic_transaction(a, b), a.transaction() as x, b.transaction() as y:
        raw = x.raw
        assert raw is y.raw
        driver_calls.clear()
        for owner, expected in ((x, "pg_catalog"), (y, "public"), (x, "pg_catalog")):
            for _ in range(3):
                assert owner.execute("SELECT current_schema()").fetchone()[0] == expected
        assert driver_calls.count(raw) == 9 + 2
        with raw.transaction(force_rollback=True):
            assert y.execute("SELECT current_schema()").fetchone()[0] == "public"
        assert y.execute("SELECT current_schema()").fetchone()[0] == "public"
        raw.execute("SET LOCAL search_path TO pg_catalog")
        assert y.execute("SELECT current_schema()").fetchone()[0] == "public"
        y.execute("SELECT set_config('search_path', 'pg_catalog', true)")
        assert y.execute("SELECT current_schema()").fetchone()[0] == "public"
    with a.read() as c:
        assert c.raw is raw
        assert c.execute("SELECT current_schema()").fetchone()[0] == "pg_catalog"


def test_failed_snapshot_and_raw_borrow_restore_next_writer(domains):
    a, _ = domains
    with a.read() as current:
        with pytest.raises(psycopg.errors.DivisionByZero), a.snapshot() as snapshot:
            assert snapshot.raw is current.raw
            snapshot.execute("SELECT 1 / 0")
        assert current.raw.autocommit and not current.in_transaction
        assert current.raw.read_only is current.raw.isolation_level is None
    with pytest.raises(RuntimeError, match="abort"), pooled_connection(a.dsn, autocommit=True) as raw:
        assert raw is current.raw
        raw.execute("SET search_path TO public")
        raw.execute("SET timezone TO 'Europe/Rome'")
        raw.read_only = True
        raw.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
        raw.deferrable = True
        raise RuntimeError("abort")
    with a.transaction() as writer:
        assert writer.raw is raw
        row = writer.execute(
            "SELECT current_schema(), current_setting('transaction_isolation'), "
            "current_setting('transaction_read_only'), current_setting('transaction_deferrable'), "
            "current_setting('TimeZone')"
        ).fetchone()
        assert tuple(row[i] for i in range(5)) == ("pg_catalog", "read committed", "off", "off", "UTC")
        writer.execute("CREATE TEMP TABLE recovered_writer (value int) ON COMMIT DROP")


def test_new_raw_session_skips_reset_and_reuse_restores_dsn_defaults(domains, driver_calls):
    a, _ = domains
    with pooled_connection(a.dsn, autocommit=True) as raw:
        assert driver_calls.count(raw) == 0
        original = raw.execute("SHOW search_path").fetchone()
        raw.execute("SET search_path TO pg_catalog")
    driver_calls.clear()
    with pooled_connection(a.dsn, autocommit=True) as again:
        assert again is raw
        assert again.execute("SHOW search_path").fetchone() == original
        assert driver_calls.count(raw) == 2  # one reset and SHOW


def test_session_change_and_failed_preview_stay_out_of_the_next_checkout(domains):
    a, _ = domains
    with a.read() as c:
        c.execute("SET search_path TO public")
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), a.readonly_snapshot() as preview:
        assert preview.raw is c.raw
        assert preview.execute("SELECT current_schema()").fetchone()[0] == a.schema
        preview.execute("CREATE TABLE must_be_read_only (n integer)")
    with a.transaction() as writer:
        assert writer.raw is c.raw
        assert writer.execute("SHOW transaction_read_only").fetchone()[0] == "off"


def test_service_and_telepus_reuse_session_without_leaking_schema_or_row_contract():
    dsn = make_conninfo(portal_database_url(), application_name="test_cross_schema")
    owner = PostgresDatabase(dsn, schema="pg_catalog", max_size=1)
    try:
        with owner.read() as c:
            pid = c.execute("SELECT pg_backend_pid()").fetchone()[0]
        with telepus.connect(dsn, "_telepus") as c:
            row = c.execute("SELECT pg_backend_pid() AS pid, current_setting('search_path') AS path").fetchone()
            assert row[0] == row["pid"] == pid
            assert row["path"] == "_telepus"
            assert list(row) == ["pid", "path"]
        with pooled_connection(dsn) as raw:
            assert raw.execute("SELECT pg_backend_pid(), current_schema()").fetchone() == (pid, "public")
        with owner.transaction() as c:
            row = c.execute("SELECT pg_backend_pid() AS pid, current_schema() AS schema").fetchone()
            assert row["pid"] == pid
            assert row[1] == "pg_catalog"
            with owner.readonly_snapshot() as independent:
                assert independent.execute("SELECT pg_backend_pid()").fetchone()[0] != pid
                assert independent.execute("SHOW transaction_read_only").fetchone()[0] == "on"
    finally:
        owner.close()


def test_shared_pool_replans_unqualified_query_for_each_schema():
    dsn = make_conninfo(portal_database_url(), application_name="test_schema_result_type")
    with pooled_connection(dsn) as raw, raw.transaction(force_rollback=True):
        for schema, datatype in (("lease_a", "integer"), ("lease_b", "text")):
            raw.execute(f"CREATE SCHEMA {schema}")
            raw.execute(f"CREATE TABLE {schema}.executions (id {datatype})")
        for schema, oid in (("lease_a", 23), ("lease_b", 25)):
            raw.execute(f"SET LOCAL search_path TO {schema}")
            for _ in range(7):
                result = raw.execute("SELECT * FROM executions")
                assert result.description[0].type_code == oid


def test_timed_out_handshake_releases_socket_with_gc_disabled():
    # Accept TCP but never answer libpq's startup packet. Keep the exception.
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        enabled = gc.isenabled()
        gc.disable()
        try:
            with pytest.raises(psycopg.OperationalError) as failed:
                PhysicalConnection.connect(host="127.0.0.1", port=server.getsockname()[1],
                                           connect_timeout=2, sslmode="disable")
            assert failed.value
            peer, _ = server.accept()
            with peer:
                peer.settimeout(1)
                while peer.recv(4096):
                    pass
        finally:
            if enabled:
                gc.enable()


def test_listener_connection_failure_backs_off_and_caps(monkeypatch):
    from unittest.mock import Mock
    listener = object.__new__(notifications._Listener)
    listener.dsn = ""
    listener.clock = Mock()
    listener.lock = threading.Lock()
    listener.subscribers = {}
    listener.stopping = Mock()
    delays = []
    listener.stopping.is_set.side_effect = lambda: len(delays) >= 7
    listener.stopping.wait.side_effect = delays.append
    monkeypatch.setattr(PhysicalConnection, "connect", Mock(side_effect=psycopg.OperationalError))
    listener._run()
    assert delays == [1, 2, 4, 8, 16, 30, 30]


def test_fork_in_open_transaction_uses_new_backend():
    import multiprocessing

    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("requires fork")
    context = multiprocessing.get_context("fork")
    db = PostgresDatabase(portal_database_url(), schema="pg_catalog")

    def child(out):
        with db.read() as c:
            out.send(tuple(c.execute("SELECT pg_backend_pid(), current_setting('application_name')").fetchone()))

    try:
        with db.transaction() as c, db.read() as reused:
            assert reused.raw is c.raw
            pid = c.execute("SELECT pg_backend_pid()").fetchone()[0]
            reader, writer = context.Pipe(duplex=False)
            with reader, writer:
                process = context.Process(target=child, args=(writer,))
                process.start()
                process.join(8)
                if process.is_alive():
                    process.kill()
                    process.join()
                    pytest.fail("child checkout hung")
                assert process.exitcode == 0
                child_pid, name = reader.recv()
                assert child_pid != pid
                assert name.endswith(f":{process.pid}")
            assert c.execute("SELECT pg_backend_pid()").fetchone()[0] == pid
    finally:
        db.close()


@pytest.mark.parametrize("sql", [
    "SELECT set_config('search_path', 'public', false)",
    "SELECT 1; SET search_path TO public",
])
def test_select_can_change_session_profile(domains, sql):
    a, _ = domains
    with a.read() as current:
        current.execute(sql)
        assert current.execute("SELECT current_schema()").fetchone()[0] == "public"
    with a.read() as reused:
        assert reused.raw is current.raw
        assert reused.execute("SELECT current_schema()").fetchone()[0] == a.schema
