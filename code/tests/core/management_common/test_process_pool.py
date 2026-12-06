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
from management_common.postgres.connections import PhysicalConnection
from management_common.postgres.database import PostgresDatabase, pooled_connection
from management_common.state import notifications
from management_portal.features.telepus import postgres as telepus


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
