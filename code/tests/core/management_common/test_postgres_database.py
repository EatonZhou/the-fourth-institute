"""
:module: platform.data
"""
from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from management_common.domain_database import DomainDatabase
from management_common.portal.database import _database_schema, portal_database_url
from management_common.postgres.commit_observation import external_effect_possible, observe, observed_failure_state
from management_common.postgres.connections import PhysicalConnection
from management_common.postgres.database import (
    PostgresConnection, PostgresDatabase, PostgresRow, _display_dsn, atomic_transaction, pooled_connection,
)


def test_connection_forwards_native_postgresql_statements_unchanged() -> None:
    """PostgresConnection 原样转发 PostgreSQL 语句和参数"""
    raw = Mock()
    connection = PostgresConnection(raw)
    connection.execute("SELECT value %% 2 FROM records WHERE id=%s", (7,))
    raw.execute.assert_called_once_with(
        "SELECT value %% 2 FROM records WHERE id=%s",
        (7,),
        prepare=None,
    )


def test_portal_row_supports_positional_named_and_mapping_access() -> None:
    """PostgresRow 支持按位置、按列名和按映射访问"""
    row = PostgresRow(("id", "title"), (7, "alpha"))
    assert row[0] == 7
    assert row["title"] == "alpha"
    assert tuple(row) == (7, "alpha")
    assert dict(row) == {"id": 7, "title": "alpha"}


def test_display_dsn_redacts_password_and_query() -> None:
    """显示用的数据库 DSN 去掉密码和查询参数"""
    assert _display_dsn(
        "postgresql://portal:secret@database.example:5432/portal?sslmode=require"
    ) == "postgresql://portal@database.example:5432/portal"


@pytest.fixture
def database():
    # A distinct DSN keeps the reuse checks independent of other fixture owners.
    dsn = make_conninfo(portal_database_url(), application_name="test_commit_boundary")
    db = PostgresDatabase(dsn, schema=_database_schema("commit_boundary"), max_size=1)
    try:
        with db.install_schema() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS items (i int UNIQUE DEFERRABLE INITIALLY DEFERRED)")
            connection.execute("CREATE OR REPLACE FUNCTION add_item() RETURNS void LANGUAGE SQL "
                               "AS 'INSERT INTO items VALUES (1)'")
        yield db
    finally:
        db.close()


@pytest.mark.parametrize("method", ["read", "read_transaction", "snapshot"])
def test_observed_reads_use_server_read_only_without_per_query_probes(database, method, statements):
    read = getattr(database, method)
    with read() as reader:
        raw = reader.raw
    statements.clear()
    query = "SELECT current_setting('transaction_read_only')"
    with observe() as evidence:
        for _ in range(3):
            with read() as reader:
                assert reader.raw is raw
                assert reader.execute(query).fetchone()[0] == "on"
                assert reader.in_transaction == (method != "read")
        assert statements == [query] * 3
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), read() as reader:
            reader.execute("SELECT add_item()")
        assert not evidence.committed and not evidence.commit_unconfirmed
    with database.transaction() as writer:
        assert writer.raw is raw
        assert writer.execute("SHOW transaction_read_only").fetchone()[0] == "off"
        assert writer.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_nested_reads_leave_commit_evidence_to_outer_writer(database):
    with observe() as evidence, database.read() as idle:
        with database.transaction() as writer:
            assert writer is idle
            with database.read() as reader, database.read_transaction() as nested:
                assert nested is reader is writer
                nested.execute("SELECT add_item()")
            assert not evidence.committed
        assert evidence.committed
        assert idle.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        assert idle.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        with observe() as nested_evidence, database.read_current() as current:
            current.execute("/* write */ WITH added AS (INSERT INTO items VALUES (2)) SELECT ';'")
            assert nested_evidence.committed
        assert idle.execute("SHOW transaction_read_only").fetchone()[0] == "on"


def test_writable_autocommit_uses_transaction_facts_even_for_function_calls(database):
    with database.read_current() as connection, observe() as evidence:
        assert connection.execute("/* read */ SELECT ';'").fetchone()[0] == ";"
        assert not evidence.committed
        connection.execute(psycopg.sql.SQL("/* implicit */ SELECT add_item()"))
        assert evidence.committed and not evidence.commit_unconfirmed
    with database.read() as reader:
        assert reader.execute("SELECT i FROM items").fetchone()[0] == 1


def test_definite_commit_failure_is_not_a_lost_acknowledgement(database):
    with observe() as evidence:
        with pytest.raises(psycopg.errors.UniqueViolation) as failure, database.transaction() as writer:
            writer.execute("INSERT INTO items VALUES (1), (1)")
        assert not evidence.committed and not evidence.commit_unconfirmed
        assert observed_failure_state(failure.value, "unknown", evidence) == "not_committed"


def test_server_setting_change_cannot_hide_a_later_implicit_write(database):
    with database.transaction() as writer:
        writer.execute("CREATE OR REPLACE FUNCTION change_mode() RETURNS text LANGUAGE SQL "
                       "AS $$ SELECT set_config('default_transaction_read_only', 'off', false) $$")
    with database.read() as reader, observe() as evidence:
        reader.execute("SELECT change_mode()")
        assert not evidence.committed
        reader.execute("SELECT add_item()")
        assert evidence.committed
    with database.read() as reader:
        assert reader.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        assert reader.execute("SELECT count(*) FROM items").fetchone()[0] == 1


@pytest.fixture
def statements(monkeypatch):
    calls = []
    execute = PhysicalConnection.execute

    def measured(connection, statement, *args, **kwargs):
        calls.append(statement)
        return execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(PhysicalConnection, "execute", measured)
    return calls


def test_domain_reads_are_fenced_and_only_issue_business_queries(statements):
    domain = DomainDatabase("read_budget", "boundary", """
        CREATE TABLE facts (n int);
        CREATE FUNCTION record_fact() RETURNS void LANGUAGE SQL AS $$ INSERT INTO facts VALUES (1) $$;
    """)
    try:
        domain.install()
        with domain.read() as reader:
            assert reader.raw.autocommit
        statements.clear()
        query = "SELECT current_setting('transaction_read_only'), count(*) FROM facts"
        with observe() as evidence:
            for _ in range(3):
                with domain.read() as reader:
                    assert reader.execute(query).fetchone() == ("on", 0)
            assert statements == [query] * 3
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), domain.read() as reader:
                reader.execute("SELECT record_fact()")
            assert not evidence.committed and not evidence.commit_unconfirmed
            with domain.transaction("owner") as writer, domain.read() as nested:
                assert nested is writer
                nested.execute("SELECT record_fact()")
                assert writer.execute(query).fetchone() == ("off", 1)
                assert not evidence.committed
            assert evidence.committed
    finally:
        domain.database.close()


def test_confirmed_evidence_elides_probes_but_not_for_a_nested_owner(database, statements):
    with observe() as outer, database.read_current() as connection:
        connection.executemany("INSERT INTO items VALUES (%s)", [])
        assert not outer.committed and not outer.commit_unconfirmed
        external_effect_possible()
        connection.execute("SELECT add_item()")
        assert outer.committed
        statements.clear()
        connection.execute("INSERT INTO items VALUES (2)")
        with database.transaction() as writer:
            writer.execute("INSERT INTO items VALUES (3)")
        assert len(statements) == 2
        with observe() as nested:
            connection.execute("SELECT i FROM items")
            assert not nested.committed
            connection.execute("WITH inserted AS (INSERT INTO items VALUES (4)) SELECT 1")
            assert nested.committed and not nested.commit_unconfirmed
        with observe() as failed:
            with pytest.raises(psycopg.errors.UniqueViolation):
                connection.execute("SELECT add_item()")
            assert not failed.committed and not failed.commit_unconfirmed
    with database.read() as connection:
        assert connection.execute("SELECT sum(i) FROM items").fetchone()[0] == 10


@pytest.mark.parametrize("boundary", ["pool", "explicit", "transaction"])
def test_independent_writes_are_observed_on_the_physical_commit(database, boundary):
    with observe() as evidence:
        with pooled_connection(database.dsn, schema=database.schema, row_factory=dict_row) as raw:
            if boundary == "transaction":
                with raw.transaction():
                    with raw.transaction():
                        raw.execute("SELECT add_item()")
                    assert not evidence.committed
            else:
                raw.execute("INSERT INTO items VALUES (1)")
                if boundary == "explicit":
                    raw.commit()
            assert evidence.committed == (boundary != "pool")
        assert evidence.committed and not evidence.commit_unconfirmed
    with observe() as rolled_back, pooled_connection(database.dsn, schema=database.schema) as raw:
        with raw.transaction(force_rollback=True):
            raw.execute("INSERT INTO items VALUES (2)")
    assert not rolled_back.committed and not rolled_back.commit_unconfirmed
    with database.read() as connection:
        assert connection.execute("SELECT i FROM items").fetchall() == [(1,)]


def test_session_lock_does_not_probe_for_a_domain_commit(database, statements):
    with database.advisory_lock(71234):
        pass
    statements.clear()
    with observe() as evidence, database.advisory_lock(71234) as held:
        assert held
        assert len(statements) == 1
    assert not evidence.committed and not evidence.commit_unconfirmed


@pytest.mark.parametrize("atomic", [True, False])
@pytest.mark.parametrize("aborted", [True, False])
def test_rolled_back_transactions_do_not_dispatch_commit_effects(database, atomic, aborted):
    effects = []
    with observe() as evidence:
        with (atomic_transaction(database) if atomic else database.transaction()):
            with database.transaction() as writer:
                database.after_commit(lambda: effects.append("committed"), connection=writer)
                writer.execute("SELECT add_item()")
                if not aborted:
                    raise psycopg.Rollback()
                with pytest.raises(psycopg.errors.DivisionByZero):
                    writer.execute("SELECT 1 / 0")
        assert not effects
        assert not evidence.committed and not evidence.commit_unconfirmed
    with database.read() as reader:
        assert reader.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_function_cannot_leave_next_writer_in_read_only_mode(database):
    with database.transaction() as install:
        install.execute("CREATE OR REPLACE FUNCTION change_mode() RETURNS text LANGUAGE SQL "
                        "AS $$ SELECT set_config('default_transaction_read_only', 'on', false) $$")
    with database.transaction() as writer:
        writer.execute("SELECT change_mode()")
    with database.transaction() as following:
        assert following.raw is writer.raw
        assert following.execute("SHOW transaction_read_only").fetchone()[0] == "off"
        following.execute("SELECT add_item()")


def test_rows_keep_their_own_result_shape_after_cursor_reuse(database):
    with database.read() as conn:
        cursor = conn.execute("SELECT i AS value, i+1 AS value FROM generate_series(1, 2) i")
        first, second = cursor.fetchall()
        cursor.execute("SELECT 4 AS other")
        assert dict(cursor.fetchone()) == {"other": 4}
        assert tuple(first) == (1, 2)
        assert dict(second) == {"value": 3}
        assert first["value"] == 2


@pytest.mark.parametrize("pipeline", [True, False])
def test_observed_autocommit_recovers_before_next_statement(database, monkeypatch, pipeline):
    if not pipeline:
        monkeypatch.setattr(psycopg.Pipeline, "is_supported", staticmethod(lambda: False))
    with database.read_current() as conn, observe() as evidence:
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute("SELECT 1 / 0")
        assert not conn.in_transaction
        with pytest.raises(psycopg.ProgrammingError):
            conn.execute("SELECT %s, %s", (1,))
        assert not conn.in_transaction
        assert not evidence.committed and not evidence.commit_unconfirmed
        conn.execute("SET search_path TO pg_catalog")
        assert conn.execute("SELECT current_schema()").fetchone()[0] == "pg_catalog"
    with database.read_current() as reused, observe() as evidence:
        assert reused.raw is conn.raw
        assert reused.execute("SELECT current_schema()").fetchone()[0] == database.schema
        reused.execute("SELECT add_item()")
        assert evidence.committed and not evidence.commit_unconfirmed


def test_lost_autocommit_reply_is_not_safe_to_replay(database, monkeypatch):
    if not psycopg.Pipeline.is_supported():
        pytest.skip("pipeline unavailable")
    pipeline = PhysicalConnection.pipeline

    @contextmanager
    def lose_response(raw):
        with pipeline(raw) as batch:
            yield batch
        raise OSError("response lost after Sync")

    with database.read_current() as conn, observe() as evidence:
        monkeypatch.setattr(PhysicalConnection, "pipeline", lose_response)
        with pytest.raises(OSError) as failure:
            conn.execute("SELECT add_item()")
        assert evidence.commit_unconfirmed and not evidence.committed
        assert observed_failure_state(failure.value, "not_committed", evidence) == "unknown"
    with database.read() as conn:
        assert conn.execute("SELECT i FROM items").fetchall() == [(1,)]
