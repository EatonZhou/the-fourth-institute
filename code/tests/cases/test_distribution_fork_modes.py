"""Full seed restore, Fork-owner conversion and clean seed reinstallation.

:module: operations.deployment
"""
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from management_common.postgres_database import _portal_row_factory
from management_portal.society_service import resident_storage
from management_portal.society_service.resident_fork_migration import migrate
from tests.cases.postgres_test_database import _binary, _postgres_environment
from tests.cases.test_distribution_application_flows import distribution_target_dsn

SEED = Path(__file__).resolve().parents[3] / "instance/example_instance/seed/database/distribution.sql"
TABLE_DDL = re.compile(r"CREATE TABLE lineage\.resident_derivations \(.*?\n\);", re.S)


@pytest.fixture
def reinstalled_target_dsn(distribution_target_dsn):
    name = "fork_seed_restore_" + uuid4().hex
    with psycopg.connect(distribution_target_dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield make_conninfo(distribution_target_dsn, dbname=name)
        finally:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def restore(dsn, path):
    result = subprocess.run([str(_binary("psql")), dsn, "-X", "-v", "ON_ERROR_STOP=1", "-f", str(path)],
        env=_postgres_environment(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-1800:]


def test_complete_seed_fork_owner_roundtrip(distribution_target_dsn, reinstalled_target_dsn, tmp_path, monkeypatch):
    source = Path(os.environ.get("PORTAL_FORK_SEED_BASE", SEED))
    original = source.read_text()
    restore(distribution_target_dsn, source)
    monkeypatch.delenv("PORTAL_DATABASE_NAMESPACE", raising=False)
    with psycopg.connect(distribution_target_dsn, row_factory=_portal_row_factory) as connection:
        connection.execute("SET search_path TO lineage")
        rows = connection.execute("SELECT * FROM resident_derivations ORDER BY resident_id").fetchall()
        assert rows
        result = migrate(connection)
        print("seed owner migration:", result)
        canonical = [dict(row) for row in connection.execute("SELECT * FROM resident_derivations ORDER BY resident_id")]
        assert len(canonical) == len(rows)
        assert all(row["fork_mode"] in {None, "", "full", "compacted", "recent", "message"} for row in canonical)
        assert "recent_rounds" in {r["column_name"] for r in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='lineage' AND table_name='resident_derivations'")}
        # Exercise real legacy rows without adding synthetic identities or
        # altering the distribution's actual data.
        connection.execute("SAVEPOINT legacy_probe")
        ids = [r[0] for r in connection.execute("SELECT resident_id FROM residents ORDER BY resident_id LIMIT 2")]
        assert len(ids) == 2
        for rid, mode in zip(ids, ("recent-17", "historical_native"), strict=True):
            connection.execute("UPDATE resident_derivations SET fork_mode=%s,recent_rounds=NULL WHERE resident_id=%s", (mode, rid))
        assert migrate(connection)["records_changed"] == 2
        converted = [dict(r) for r in connection.execute("SELECT resident_id,fork_mode,recent_rounds FROM resident_derivations WHERE resident_id=ANY(%s) ORDER BY resident_id", (ids,))]
        assert [(r["fork_mode"], r["recent_rounds"]) for r in converted] == [("recent", 17), ("full", None)]
        connection.execute("ROLLBACK TO SAVEPOINT legacy_probe")
        fields = list(canonical[0])
        emitted = {}
        for row in canonical:
            statement = sql.SQL("INSERT INTO {} ({}) VALUES ({});").format(
                sql.Identifier("lineage", "resident_derivations"),
                sql.SQL(",").join(map(sql.Identifier, fields)),
                sql.SQL(",").join(sql.Literal(row[key]) for key in fields))
            emitted[row["resident_id"]] = statement.as_string(connection)

    dumped = subprocess.run([str(_binary("pg_dump")), distribution_target_dsn, "--schema-only", "--no-owner", "--no-privileges", "--table=lineage.resident_derivations"],
        env=_postgres_environment(), capture_output=True, text=True)
    assert dumped.returncode == 0, dumped.stderr[-1500:]
    before, after = TABLE_DDL.search(original), TABLE_DDL.search(dumped.stdout)
    assert before and after
    generated = original[:before.start()] + after.group() + original[before.end():]
    # Only the named table's statements are replaced, using PostgreSQL's
    # typed SQL literal adapter; other tables remain byte-for-byte unchanged.
    inserts = re.compile(r'^INSERT INTO (?:"lineage"\."resident_derivations"|lineage\.resident_derivations) [^\n]*;$', re.M)
    seen = set()
    def replace_insert(match):
        rid = re.search(r"VALUES \('(resident_[0-9a-f]{12})'", match.group())
        assert rid and rid[1] not in seen
        seen.add(rid[1])
        return emitted[rid[1]]
    generated = inserts.sub(replace_insert, generated)
    assert seen == set(emitted)
    assert inserts.sub("", TABLE_DDL.sub("", original)) == inserts.sub("", TABLE_DDL.sub("", generated))
    target = tmp_path / "distribution.sql"
    target.write_text(generated)
    restore(reinstalled_target_dsn, target)
    with psycopg.connect(reinstalled_target_dsn, row_factory=_portal_row_factory) as connection:
        connection.execute("SET search_path TO lineage")
        assert [dict(row) for row in connection.execute("SELECT * FROM resident_derivations ORDER BY resident_id")] == canonical
        # A fresh installation reads/writes canonical recent records before
        # any old-mode migration runs on this database.
        record = {"fork_mode": "recent", "recent_rounds": 23}
        resident_storage.validate_record_fields(record)
        rid = connection.execute("SELECT resident_id FROM residents ORDER BY resident_id LIMIT 1").fetchone()[0]
        encoded = resident_storage.encode("recent_rounds", record["recent_rounds"], "integer")
        connection.execute("UPDATE resident_derivations SET fork_mode=%s,recent_rounds=%s WHERE resident_id=%s", (record["fork_mode"], encoded, rid))
        row = connection.execute("SELECT fork_mode,recent_rounds FROM resident_derivations WHERE resident_id=%s", (rid,)).fetchone()
        assert dict(row) == record
        assert migrate(connection) == {"column_added": False, "records_changed": 0}
    # Generation is opt-in and writes only the requested private artifact.
    if output := os.environ.get("PORTAL_FORK_SEED_OUTPUT"):
        Path(output).write_text(generated)
