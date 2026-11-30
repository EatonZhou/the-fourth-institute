"""Instruction storage is installed by its owner, outside request handling.

:module: isa.instructions

:feature: workbench
"""
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4
import os

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from management_common.postgres.database import PostgresDatabase
from management_common.runtime_configuration import configuration, using_configuration
from management_portal.hatg.contracts import InstructionCall
from management_portal.hatg.store import ExecutionStore
from tests.core.management_common.postgres_test_database import choose_test_database


@pytest.fixture(scope="module")
def server_dsn():
    return choose_test_database(os.environ)


@pytest.fixture
def runtime(server_dsn, monkeypatch, tmp_path):
    from tests.support.instance_test_support import select_instance
    instance = select_instance(monkeypatch, tmp_path / "instance")
    with using_configuration(replace(configuration(), instance=instance, database_url=server_dsn,
                                     database_namespace="install_" + uuid4().hex[:8])):
        yield


@pytest.fixture
def database(server_dsn, runtime):
    database = PostgresDatabase(server_dsn, schema="isa_install_" + uuid4().hex[:12])
    yield database
    database.close()
    with psycopg.connect(server_dsn) as connection:
        connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(database.schema)))


def reserve(store, key="same"):
    return store.begin(
        instruction_id="inst_exe_" + uuid4().hex[:20],
        call=InstructionCall("Probe", {}, idempotency_key=key),
        declaration=SimpleNamespace(parameter_map={}),
        caller="alice", entry="resident", scope=("caller", "alice"),
        now="2026-11-30T00:00:00Z",
    )


def test_construct_and_missing_read_do_not_install(database):
    store = ExecutionStore(database)
    with pytest.raises(psycopg.errors.UndefinedTable):
        store.get("absent")
    with psycopg.connect(database.dsn) as connection:
        assert connection.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (database.schema,)).fetchone() is None


def test_jsonb_receipt_replay_and_pending_recovery_without_ddl_permission(database):
    owner = ExecutionStore(database)
    owner.install()
    role = "isa_client_" + uuid4().hex[:12]
    with psycopg.connect(database.dsn) as connection:
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
        connection.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(database.schema), sql.Identifier(role)))
        connection.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(database.schema), sql.Identifier(role)))
    client = PostgresDatabase(make_conninfo(database.dsn, user=role), schema=database.schema)
    try:
        store = ExecutionStore(client)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with client.transaction() as connection:
                connection.execute("CREATE TABLE forbidden(id int)")
        first, replay = reserve(store)
        assert not replay
        receipt = store.get(first["instruction_id"])
        assert receipt["references"] is None and receipt["error"] is None
        store.finish(first["instruction_id"], status="failed", now="2026-11-30T00:00:01Z", result={"resource_id": "paper_0123456789ab"},
                     error={"code": "instruction.projection_pending", "message": "pending", "retryable": True, "commit_state": "committed"})
        assert [row["instruction_id"] for row in store.pending_projections()] == [first["instruction_id"]]
        store.finish(first["instruction_id"], status="committed", now="2026-11-30T00:00:02Z", result={"resource_id": "paper_0123456789ab"})
        second, replay = reserve(store)
        assert replay and second["instruction_id"] == first["instruction_id"]
        assert second["references"] == {"resource_id": "paper_0123456789ab"}
        assert second["error"] is None
        assert store.pending_projections() == []
        before = owner.get(first["instruction_id"])
        owner.install()
        assert owner.get(first["instruction_id"]) == before
    finally:
        client.close()
        with psycopg.connect(database.dsn) as connection:
            connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_failed_install_rolls_back_schema_and_tables(database, monkeypatch):
    from management_portal.hatg import store as module
    install = module.create_schema
    def fail_after_tables(connection):
        install(connection)
        connection.execute("SELECT 1/0")
    monkeypatch.setattr(module, "create_schema", fail_after_tables)
    with pytest.raises(psycopg.errors.DivisionByZero):
        ExecutionStore(database).install()
    with psycopg.connect(database.dsn) as connection:
        assert connection.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (database.schema,)).fetchone() is None


def test_native_jsonb_receipts_keep_location_codec(database, runtime):
    store = ExecutionStore(database)
    store.install()
    first, _ = reserve(store)
    path = str(configuration().manifest.area("projects") / "one" / "file.md")
    store.finish(first["instruction_id"], status="committed", now="2026-11-30T00:00:02Z",
                 result={"resource_id": "repo_0123456789ab", "path": path},
                 declaration=SimpleNamespace(replay_fields=("path",)))
    with database.read() as connection:
        raw = connection.execute("SELECT references_json FROM instruction_executions").fetchone()[0]
    assert raw == {"resource_id": "repo_0123456789ab", "path": "projects:one/file.md"}
    assert store.get(first["instruction_id"])["references"] == {"resource_id": "repo_0123456789ab", "path": path}


def test_publisher_explicit_install_keeps_event_identity(server_dsn, runtime):
    """:module: operations.deployment"""
    from management_common.portal import release_events as events
    config = replace(configuration(), database_url=server_dsn, database_namespace="publisher_" + uuid4().hex[:8])
    with using_configuration(config):
        with pytest.raises(psycopg.errors.UndefinedTable):
            events.latest_sequence()
        events.install()
        event = {"status": "completed", "ok": True, "commit": "a" * 40, "active_commit": "a" * 40,
                 "started_at": "2026-11-30T00:00:00Z", "completed_at": "2026-11-30T00:00:01Z"}
        first = events.record(event)
        events.install()
        assert events.record(event) == first
        assert events.latest_sequence() == first
        assert events.after(0)[0]["commit"] == "a" * 40


def test_workbench_jsonb_preferences_and_role_conflicts(runtime, monkeypatch):
    """:module: workbench.panels"""
    from management_portal.workbench.store import Store, ProjectionError
    from management_portal.society_service.workflow.workflow_bindings_store import WorkflowBindingStore
    store = Store()
    bindings = WorkflowBindingStore()
    with pytest.raises(psycopg.errors.UndefinedTable):
        store.role_request("workbench", "lineage", "slot")
    with pytest.raises(psycopg.errors.UndefinedTable):
        bindings.get("lineage", "resident", "workflow")
    store.install()
    assert bindings.get("lineage", "resident", "workflow") is None
    # This storage test supplies the result of the unchanged visibility owner.
    # state() must still invoke that boundary on every request.
    reads = []
    def visible(app_id, actor):
        reads.append((app_id, actor))
        return {"manifest": {"sidebar": [{"id": "left"}, {"id": "right"}]}}
    monkeypatch.setattr(store, "get", visible)
    assert store.state("workbench", "alice", {"zoom": 2}, panel="left") == {"zoom": 2}
    assert store.state("workbench", "alice", {"expanded": True}, panel="right") == {"expanded": True}
    assert store.state("workbench", "alice", panel="left") == {"zoom": 2}
    assert store.state("workbench", "bob") == {}
    with pytest.raises(ProjectionError, match="64 KB"):
        store.state("workbench", "alice", {"text": "x" * 64000})
    store.save_role_request("workbench", "lineage", "slot", "alice", {"resident_id": "resident_0123456789ab"})
    with pytest.raises(ProjectionError, match="主体不匹配"):
        store.save_role_request("workbench", "lineage", "slot", "bob", {"resident_id": "resident_ffffffffffff"})
    before = store.role_request("workbench", "lineage", "slot")
    store.install()
    assert store.role_request("workbench", "lineage", "slot") == before
    assert before == {"actor": "alice", "resident_id": "resident_0123456789ab"}
    assert reads == [("workbench", "alice")] * 3 + [("workbench", "bob"), ("workbench", "alice")]


def test_owner_partitions_preserve_local_replay_and_expiry_identity(runtime, server_dsn):
    from management_common.portal.database import portal_database
    from management_portal.hatg.receipt_schema import SERVICE_SCHEMAS

    stores = {service: ExecutionStore(portal_database(schema=name)) for service, name in SERVICE_SCHEMAS.items()}
    root = portal_database(schema="instruction_receipts")
    try:
        # Older portable snapshots can contain empty ordinary receipt tables.
        legacy = stores["society"].database
        with legacy.install_schema() as connection:
            connection.execute("CREATE TABLE instruction_retry_guards (request_digest TEXT PRIMARY KEY, "
                               "expired_at TIMESTAMPTZ NOT NULL)")
            connection.execute("ALTER TABLE instruction_retry_guards ADD COLUMN service TEXT NOT NULL DEFAULT 'society'")
            old_oid = connection.execute("SELECT 'instruction_retry_guards'::regclass::oid").fetchone()[0]
        for store in stores.values():
            store.install()
            record, _ = reserve(store)
            assert store.get(record["instruction_id"])["caller"] == "alice"
            with store.database.transaction() as connection:
                connection.execute("INSERT INTO instruction_retry_guards VALUES ('same-digest', now())")
        stores["society"].install()
        with root.transaction() as connection:
            for name in ("instruction_executions", "instruction_retry_guards"):
                rows = connection.execute(f"SELECT service, count(*) FROM {name} GROUP BY service").fetchall()
                assert dict(rows) == dict.fromkeys(stores, 1)
            assert connection.execute("SELECT tableoid FROM instruction_retry_guards "
                                      "WHERE service='society'").fetchone()[0] == old_oid
        with stores["web"].database.transaction() as connection:
            with pytest.raises(psycopg.errors.CheckViolation), connection.raw.transaction():
                connection.execute("INSERT INTO instruction_retry_guards(service,request_digest,expired_at) "
                                   "VALUES ('resource', 'other', now())")
            connection.execute("DELETE FROM instruction_retry_guards WHERE request_digest='same-digest'")
        with root.transaction() as connection:
            assert connection.execute("SELECT count(*) FROM instruction_retry_guards").fetchone()[0] == 3
    finally:
        databases = [store.database for store in stores.values()] + [root]
        with psycopg.connect(server_dsn) as connection:
            for db in databases:
                db.close()
                connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(db.schema)))
