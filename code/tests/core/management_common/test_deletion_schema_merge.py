"""Offline retirement of the old claims view preserves the canonical queue."""

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from management_common.portal.database import _database_schema
from scripts.migrations import state_cutover_resource as cutover
from tests.support.feature_storage_installation_support import configured, runtime


@pytest.fixture
def claims_pair(configured):
    owner = cutover.rel("directory_lifecycle", "claims")
    alias = cutover.rel("directory_deletion", "claims")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        for key in ("directory_deletion", "directory_lifecycle"):
            conn.execute(
                sql.SQL("CREATE SCHEMA {}").format(
                    sql.Identifier(_database_schema(key))
                )
            )
        conn.execute(
            f"CREATE TABLE {owner}(claim text PRIMARY KEY, state text, attempts int)"
        )
        conn.execute(f"INSERT INTO {owner} VALUES ('a','queued',0),('b','running',2)")
        conn.commit()
        yield conn, owner, alias


def test_locked_alias_cutover_rolls_back_then_keeps_oid_and_inflight_claims(
    configured, claims_pair
):
    conn, owner, alias = claims_pair
    conn.execute(f"CREATE VIEW {alias} AS SELECT * FROM {owner}")
    original = conn.execute("SELECT %s::regclass::oid AS oid", (owner,)).fetchone()
    claims = conn.execute(f"SELECT * FROM {owner} ORDER BY claim").fetchall()
    conn.commit()
    with psycopg.connect(configured.database_url) as reader:
        reader.execute(f"SELECT * FROM {alias}")
        with pytest.raises(psycopg.errors.LockNotAvailable), conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '100ms'")
            cutover.migrate(conn)
    assert conn.execute(f"SELECT * FROM {alias} ORDER BY claim").fetchall() == claims
    for _ in range(2):
        cutover.migrate(conn)
        assert (
            conn.execute("SELECT to_regclass(%s) AS rel", (alias,)).fetchone()["rel"]
            is None
        )
        assert (
            conn.execute("SELECT %s::regclass::oid AS oid", (owner,)).fetchone()
            == original
        )
        assert (
            conn.execute(f"SELECT * FROM {owner} ORDER BY claim").fetchall() == claims
        )


@pytest.mark.parametrize("unexpected", ["physical", "unrelated_view", "dependent_view"])
def test_unexpected_relation_aborts_and_preserves_canonical_queue(
    claims_pair, unexpected
):
    conn, owner, alias = claims_pair
    if unexpected == "physical":
        conn.execute(f"CREATE TABLE {alias}(n int)")
    elif unexpected == "unrelated_view":
        conn.execute(f"CREATE VIEW {alias} AS SELECT 1 AS n")
    else:
        conn.execute(f"CREATE VIEW {alias} AS SELECT * FROM {owner}")
        external = cutover.rel("directory_lifecycle", "external_view")
        conn.execute(f"CREATE VIEW {external} AS SELECT * FROM {alias}")
    conn.commit()
    with (
        pytest.raises((ValueError, psycopg.errors.DependentObjectsStillExist)),
        conn.transaction(),
    ):
        cutover.migrate(conn)
    assert conn.execute("SELECT to_regclass(%s) AS rel", (alias,)).fetchone()["rel"]
    assert conn.execute(f"SELECT count(*) AS n FROM {owner}").fetchone()["n"] == 2
