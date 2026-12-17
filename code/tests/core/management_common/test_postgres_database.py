"""
:module: platform.data
"""
from __future__ import annotations

from unittest.mock import Mock

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from management_common.portal.database import _database_schema, portal_database_url
from management_common.postgres.commit_observation import observe, observed_failure_state
from management_common.postgres.connections import PhysicalConnection
from management_common.postgres.database import PostgresConnection, PostgresDatabase, PostgresRow, _display_dsn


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
def test_observed_reads_use_server_read_only_without_per_query_probes(database, method, monkeypatch):
    read = getattr(database, method)
    with read() as reader:
        raw = reader.raw
    calls = []
    execute = PhysicalConnection.execute

    def measured(connection, statement, *args, **kwargs):
        calls.append(statement)
        return execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(PhysicalConnection, "execute", measured)
    query = "SELECT current_setting('transaction_read_only')"
    with observe() as evidence:
        for _ in range(3):
            with read() as reader:
                assert reader.raw is raw
                assert reader.execute(query).fetchone()[0] == "on"
                assert reader.in_transaction == (method != "read")
        assert calls == [query] * 3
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
