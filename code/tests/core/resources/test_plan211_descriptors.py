"""Live descriptor reads and the offline conversion of their persisted representations."""
from contextlib import contextmanager, nullcontext
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from management_common.state import deletions
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore, descriptor_resource_record
from management_portal.resources.service import ResourceService
from scripts.migrations import plan211_descriptors as migration

RID = "resident_0123456789ab"


def test_committed_deletion_hides_descriptors_before_async_cleanup():
    store = CollaborationDescriptorStore()
    descriptor = store.put({"resource_id": RID, "project_ids": ["demo"], "attributes": {"backend": "native"}})
    record = descriptor_resource_record(descriptor)
    service = ResourceService(collaboration_store=store)
    assert {"status", "deleted_at"}.isdisjoint(descriptor)
    assert {"status", "deleted_at"}.isdisjoint(record["attributes"])
    assert store.list("resident") == [descriptor]
    assert store.resident_descriptors([RID])[RID] == descriptor
    assert service._collaboration_descriptors([record])[0]["attributes"] == record["attributes"]
    with store._registry.database.transaction() as conn:
        deletions.record(conn, "resident", RID, cause="retire", deleted_by="test")
    assert store._registry.get("resident", RID)  # Async cleanup is deliberately pending.
    assert store.list("resident") == store.readonly_list("resident") == []
    assert store.resident_descriptors([RID]) == {}
    assert service._collaboration_descriptors([record]) == []
    with pytest.raises(KeyError):
        service.get(RID)
    with pytest.raises(PermissionError):
        store.put({"resource_id": RID, "title": "replay"})


@pytest.mark.parametrize("fields", [{"status": "active"}, {"deleted_at": ""},
                                    {"attributes": {"status": "deleted"}}, {"attributes": {"deleted_at": ""}}])
def test_sync_rejects_lifecycle_fields_before_any_owner_write(fields):
    service = ResourceService()
    with pytest.raises(ValueError):
        service.sync_collaboration_resource({"resource_id": RID, **fields}, domain_identity="society-service")


def test_live_producer_retry_and_deletion_with_an_unflushed_source(monkeypatch):
    from management_portal.resources import service_collaboration
    from management_portal import permission_system

    # Society owns validation of a live event against the canonical row. Exercise
    # the boundary with its new event shape and the real registry transaction.
    ports = SimpleNamespace(projection_transaction=lambda *_: nullcontext(None),
                            live_projection=lambda descriptor, *_: descriptor)
    monkeypatch.setattr(service_collaboration, "society", lambda: ports)
    monkeypatch.setattr(permission_system, "sync_resource", lambda *_args, **_kwargs: False)
    store = CollaborationDescriptorStore()
    index = Mock()
    service = ResourceService(collaboration_store=store, index_provider=index)
    doc = {"resource_id": RID, "updated_at": "2026-04-01T00:00:00Z"}
    first = service.sync_collaboration_resource(doc, domain_identity="society-service")
    revisions = store._registry.revisions(["resident", "domain_live_sources"])
    assert service.sync_collaboration_resource(doc, domain_identity="society-service") == first
    assert revisions == store._registry.revisions(["resident", "domain_live_sources"])
    assert store._registry.get("domain_live_sources", RID) == first["descriptor"]
    assert index.project_updated.call_count == 2
    with store._registry.database.transaction() as conn:
        deletions.record(conn, "resident", RID, cause="retired", deleted_by="test")
    for late in (doc, {**doc, "title": "late event"}):
        with pytest.raises(PermissionError):
            service.sync_collaboration_resource(late, domain_identity="society-service")
    assert revisions == store._registry.revisions(["resident", "domain_live_sources"])


@contextmanager
def migration_database():
    # The runner supplies its own isolated server. Exercise the literal deployment schemas.
    dsn = os.environ["PORTAL_POSTGRES_TEST_DSN"]
    name = "descriptors_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute("CREATE DATABASE " + name)
        try:
            with psycopg.connect(dsn, dbname=name, row_factory=dict_row) as conn:
                for schema in ("resource_registry", "resource_release", "society", "workspace"):
                    conn.execute("CREATE SCHEMA " + schema)
                for table, column in migration.OWNERS.values():
                    conn.execute(f"CREATE TABLE {table} ({column} text PRIMARY KEY)")
                conn.execute(f"CREATE SEQUENCE {migration.SEQUENCE} START WITH 10")
                conn.execute(f"CREATE TABLE {migration.COLLECTIONS}(collection text PRIMARY KEY,revision bigint)")
                conn.execute(f"CREATE TABLE {migration.DELETIONS}(kind text,resource_id text)")
                for table in (migration.DESCRIPTORS, migration.SOURCES):
                    conn.execute(f"CREATE TABLE {table}(collection text,document_id text,revision bigint,document_json jsonb)")
                conn.execute(f"CREATE TABLE {migration.INDEX}(resource_id text PRIMARY KEY,adapter text,record_json jsonb)")
                conn.execute("INSERT INTO society.residents VALUES (%s)", (RID,))
                for table, collection in ((migration.DESCRIPTORS, "resident"), (migration.SOURCES, "domain_live_sources")):
                    doc = {"resource_id": RID, "attributes": {"backend": "native"}, "status": "active", "deleted_at": ""}
                    conn.execute(f"INSERT INTO {migration.COLLECTIONS} VALUES (%s,2)", (collection,))
                    conn.execute(f"INSERT INTO {table} VALUES (%s,%s,1,%s)", (collection, RID, Jsonb(doc)))
                indexed = {"resource_id": RID, "resource_type": "resident", "source": {"adapter": "collaboration"},
                           "attributes": {"status": "active", "deleted_at": "", "extra": [1, 2]}}
                conn.execute(f"INSERT INTO {migration.INDEX} VALUES (%s,'collaboration',%s)", (RID, Jsonb(indexed)))
                conn.commit()
                yield conn, name
        finally:
            admin.execute("DROP DATABASE " + name)


def test_reviewed_conversion_is_atomic_scoped_and_repeatable():
    with migration_database() as (conn, name):
        def run(action, receipt=None):
            with conn.transaction():
                return migration.run(conn, action, name, receipt)

        receipt = run("dry-run")
        assert list(receipt["counts"].values()) == [1, 1, 1]
        with pytest.raises(ValueError, match="postcondition"):
            run("verify", receipt)
        with pytest.raises(ValueError, match="target"):
            run("apply", {**receipt, "identity": {}})
        with conn.transaction():
            conn.execute(f"UPDATE {migration.DESCRIPTORS} SET revision=2")
        with pytest.raises(ValueError, match="revisions"):
            run("apply", receipt)
        current = run("dry-run")
        with conn.transaction():
            conn.execute(f"INSERT INTO {migration.DELETIONS} VALUES ('resident',%s)", (RID,))
        with pytest.raises(ValueError, match="owner"):
            run("apply", current)
        with conn.transaction():
            conn.execute(f"DELETE FROM {migration.DELETIONS}")
            conn.execute(f"ALTER TABLE {migration.INDEX} ADD CHECK (record_json->'attributes' ? 'status')")
        with pytest.raises(psycopg.errors.CheckViolation):
            run("apply", current)
        assert run("dry-run") == current
        with conn.transaction():
            conn.execute(f"ALTER TABLE {migration.INDEX} DROP CONSTRAINT resource_index_records_record_json_check")
        done = run("apply", current)
        assert done["counts"] == {}
        assert run("verify", current) == run("apply", current) == done
        record = conn.execute(f"SELECT record_json FROM {migration.INDEX}").fetchone()["record_json"]
        assert record["attributes"] == {"extra": [1, 2]}
