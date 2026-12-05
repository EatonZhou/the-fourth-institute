"""Exercise the retirement on the test runner's isolated PostgreSQL server."""
import os
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest

from management_portal.resources.registry_import import create_record_table
from scripts.migrations import plan211_metadata as migration


@pytest.fixture
def target(monkeypatch):
    schema = "metadata_" + uuid4().hex
    monkeypatch.setattr(migration, "_database_schema", lambda name: schema)
    monkeypatch.setattr(migration, "collection_tables", lambda: {"report": "report_records"})
    from management_portal.resources import registry_store
    monkeypatch.setattr(registry_store, "collection_tables", migration.collection_tables)
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("CREATE SCHEMA " + schema)
            conn.execute(f"CREATE TABLE {schema}.tasks(kind text,subject text,payload jsonb,ended_at timestamptz)")
            conn.execute(f"CREATE TABLE {schema}.registry_collections(collection text PRIMARY KEY,revision bigint)")
            conn.execute(f"INSERT INTO {schema}.registry_collections VALUES('deliverable',19),('device',2),('custom',3)")
            create_record_table(conn, schema, "report", "report_records")
            create_record_table(conn, schema, migration.MEDIA_KIND, migration.MEDIA)
            conn.execute(f"INSERT INTO {schema}.report_records VALUES('report','report_abc',2,'{{}}')")
            project(conn, schema, True)
        try:
            yield conn, schema
        finally:
            conn.rollback()
            conn.execute("DROP SCHEMA " + schema + " CASCADE")


def project(conn, schema, media):
    union = f" UNION ALL SELECT * FROM {schema}.{migration.MEDIA}" if media else ""
    conn.execute(f"CREATE OR REPLACE VIEW {schema}.current_resource_documents AS "
                 f"SELECT * FROM {schema}.report_records" + union)


def run(conn, mode, receipt=None):
    with conn.transaction():
        return migration.execute(conn, mode, receipt)


def test_apply_verify_and_repeat_preserve_other_owners(target):
    conn, schema = target
    receipt = run(conn, "dry-run")
    assert [(r["collection"], r["revision"]) for r in receipt["counters"]] == [("deliverable", 19)]
    with pytest.raises(ValueError, match="identities"):
        run(conn, "apply", {**receipt, "identity": {}})
    with pytest.raises(ValueError, match="remains"):
        run(conn, "verify", receipt)
    applied = run(conn, "apply", receipt)
    assert applied["media_oid"] is None and not applied["counters"]
    assert run(conn, "apply", receipt) == run(conn, "verify", receipt) == applied
    assert {r["collection"] for r in conn.execute(f"SELECT * FROM {schema}.registry_collections")} == {"device", "custom"}
    assert conn.execute(f"SELECT document_id FROM {schema}.current_resource_documents").fetchone()["document_id"] == "report_abc"


def test_refuse_stale_counter_and_live_media(target):
    conn, schema = target
    receipt = run(conn, "dry-run")
    with conn.transaction():
        conn.execute(f"UPDATE {schema}.registry_collections SET revision=19 WHERE collection='deliverable'")
    with pytest.raises(ValueError, match="version changed"):
        run(conn, "apply", receipt)
    with conn.transaction():
        conn.execute(f"INSERT INTO {schema}.tasks VALUES(%s,'workspace_abc','{{}}',NULL)", (migration.KIND,))
    with pytest.raises(ValueError, match="unfinished"):
        run(conn, "dry-run")
    with conn.transaction():
        conn.execute(f"DELETE FROM {schema}.tasks")
        conn.execute(f"INSERT INTO {schema}.{migration.MEDIA} VALUES(%s,'id',5,'{{}}')", (migration.MEDIA_KIND,))
    with pytest.raises(ValueError, match="document"):
        run(conn, "apply", receipt)
    assert conn.execute(f"SELECT count(*) AS count FROM {schema}.{migration.MEDIA}").fetchone()["count"] == 1


def test_installed_registry_view_and_job_owner_retirement():
    from management_common.portal.database import _database_schema, portal_database_url
    from management_portal.resources.registry_store import get_registry_store, collection_tables

    get_registry_store().install()
    registry = _database_schema("resource_registry")
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as conn:
        fresh = run(conn, "dry-run")
        assert fresh["media_oid"] is None
        # Reconstruct the old view using all installed owners in this isolated registry.
        with conn.transaction():
            create_record_table(conn, registry, migration.MEDIA_KIND, migration.MEDIA)
            tables = [*dict.fromkeys(collection_tables().values()), migration.MEDIA]
            conn.execute(f"CREATE OR REPLACE VIEW {registry}.current_resource_documents AS " +
                         " UNION ALL ".join(f"SELECT collection,document_id,revision,document_json FROM {registry}.{t}"
                                            for t in tables))
            for index, name in enumerate(migration.RETIRED, start=1):
                conn.execute(f"INSERT INTO {registry}.registry_collections VALUES(%s,%s)", (name, index))
        receipt = run(conn, "dry-run")
        assert len(receipt["counters"]) == 8
        assert run(conn, "apply", receipt)["media_oid"] is None
        assert run(conn, "verify", receipt) == fresh
