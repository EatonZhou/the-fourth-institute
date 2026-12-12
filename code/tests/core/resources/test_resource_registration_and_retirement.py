"""Resource deletion, registration, notifications and cleanup."""

import psycopg
from psycopg.rows import dict_row
import pytest

from management_common.state import deletions
from management_common.tasks import store as tasks
from tests.support.feature_storage_installation_support import configured, database_environment, runtime


def relation(domain, name):
    from psycopg import sql
    from management_common.portal.database import _database_schema

    return sql.Identifier(_database_schema(domain), name).as_string()


def install_deletions(conn):
    from management_common.portal.database import _database_schema
    from psycopg import sql

    conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(_database_schema("resource_registry"))))
    deletions.initialize(conn)


def test_registration_and_deleted_replay(configured):
    from management_portal.resources.registration import ResourceRegistrationStore

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        install_deletions(conn)
    owner = ResourceRegistrationStore()
    owner.install()
    args = dict(actor="resident_original", operation_id="register-one")
    calls = []

    def allocate():
        calls.append(True)
        return "repo_0123456789ab"

    resource, created = owner.reserve("repo", {"title": "A"}, allocate=allocate, **args)
    assert created
    assert owner.reserve("repo", {"title": "A"}, allocate=allocate, **args) == (
        resource,
        False,
    )
    assert calls == [True]
    with pytest.raises(ValueError, match="different arguments"):
        owner.reserve("repo", {"title": "B"}, allocate=allocate, **args)
    owner.complete(resource)
    with owner._database.transaction() as conn:
        assert deletions.record(
            conn, "repo", resource, cause="remove-one", deleted_by="original", title="A"
        )
        assert not deletions.record(
            conn, "repo", resource, cause="remove-two", deleted_by="other", title="B"
        )
    assert owner.verify_deleted("repo", {"title": "A"}, resource_id=resource, **args)[
        "completed"
    ]
    with pytest.raises(KeyError):
        owner.existing("repo", {"title": "A"}, **args)


def test_cleanup_groups_frozen_paths_and_fences_article_reuse(configured):
    from management_portal.resources.directory.registrations import record_removal
    from management_common.tasks.schema import schema, install_schema

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        install_deletions(conn)
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        record_removal(conn, "article", "article_1234567890ab", actor="owner")
        record_removal(conn, "article", "article_1234567890ac", actor="owner")
        identity = "article_1234567890ab"
        plan = {"preserved_paths": ["keep"], "cleanup_roots": []}
        from management_portal.resources.directory.identity_lifecycle import freeze_directory, directory_plan
        freeze_directory(conn, identity, "directory-key", plan)
        assert directory_plan(conn, identity) == {
            "root": "directory-key",
            "plan": plan,
        }
        with pytest.raises(ValueError, match="cleanup"):
            deletions.release_for_reuse(conn, "article", identity)
        jobs = schema() + ".tasks"
        receipt = conn.execute(f"SELECT task_id,payload FROM {jobs}").fetchone()
        assert [obj["resource_id"] for obj in receipt["payload"]["objects"]] == [
            identity,
            "article_1234567890ac",
        ]
        conn.execute(
            f"UPDATE {jobs} SET state='succeeded',ended_at=now() WHERE task_id=%s",
            (receipt["task_id"],),
        )
        assert deletions.release_for_reuse(conn, "article", identity)
        assert deletions.get(conn, "article", "article_1234567890ac")


def test_project_reuse_checks_scope_and_original_deletion_receipt(database_environment, monkeypatch):
    from management_common.tasks.schema import install_schema, schema
    from management_portal.resources.project_deletion_effects import (
        freeze,
        receipt_for_actor,
    )
    from management_portal.resources import lifecycle_record_store
    from management_common.portal.database import _database_schema
    from psycopg import sql

    project = "repeatable project"
    cause = "generation-one"
    actor = "deleter"
    dsn, _ = database_environment
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        install_deletions(conn)
        lifecycle_record_store.initialize(conn, _database_schema("resource_registry"))
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        receipt = dict(
            project_id=project,
            resource_ids=[project],
            deleted_at="2026-12-04T00:00:00Z",
            deleted_by=actor,
            deletion_id=cause,
        )
        with deletions.operation("SocietyService", cause):
            freeze(conn, project, {"title": "Original project"}, receipt, cause)
        scope = relation("resource_lifecycle", "scopes")
        alloc = relation("resource_lifecycle", "allocations")
        conn.execute(
            sql.SQL("CREATE SCHEMA {}").format(
                sql.Identifier(_database_schema("resource_lifecycle"))
            )
        )
        conn.execute(f"CREATE TABLE {scope}(id text PRIMARY KEY,state text NOT NULL)")
        conn.execute(
            f"CREATE TABLE {alloc}(ordinal bigserial PRIMARY KEY,resource_id text UNIQUE,scope_id text REFERENCES {scope}(id),released boolean)"
        )
        conn.execute(f"INSERT INTO {scope} VALUES ('original','open')")
        conn.execute(f"INSERT INTO {alloc}(resource_id,scope_id,released) VALUES (%s,'original',true)", (project,))
        conn.commit()
        assert receipt_for_actor(project, "another") is None
        assert receipt_for_actor(project, actor)["effects"]["status"] == "pending"
        conn.execute(
            f"UPDATE {schema()}.tasks SET state='succeeded',ended_at=now() WHERE task_id=%s",
            (cause,),
        )
        from management_common.resource import lifecycle
        monkeypatch.setattr(lifecycle, "current_lifecycle", lambda: "original")
        with pytest.raises(ValueError, match="scope"):
            deletions.release_for_reuse(conn, "project", project)
        assert deletions.get(conn, "project", project)["cause"] == cause
        conn.execute(f"UPDATE {scope} SET state='complete'")
        assert deletions.release_for_reuse(conn, "project", project)
        assert not conn.execute(f"SELECT 1 FROM {alloc}").fetchone()
        history = tasks.read_task(conn, "deletion-cleanup.society", cause)
        assert history["payload"]["project"] == receipt and history["actor"] == actor


def test_expired_confirmation_requires_own_lease_and_leaves_other_receipts(configured):
    from management_common.tasks.schema import install_schema, schema
    from management_portal.resources.content_changes import ContentChangeStore
    from management_portal.resources.content_retention import settle_terminal

    owner = ContentChangeStore()
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        install_deletions(conn)
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        table = relation("resource_registry", "content_changes")
        conn.execute(
            f"CREATE TABLE {table}(execution_id text,actor text,change_id text)"
        )
        conn.execute(
            f"INSERT INTO {table} VALUES ('run','original','a'),('run','other','b'),('next','original','c')"
        )
        tasks.enqueue(
            conn,
            kind="society.resident_terminal",
            task_id="observe",
            subject="original",
            payload={
                "observer": "resource_changes",
                "execution_id": "run",
                "fact": {"resident_id": "original"},
            },
        )
        conn.execute(f"""UPDATE {schema()}.tasks SET state='expiring',lease_owner='scanner',attempts=2,
                        lease_until=now()+interval '1 minute' WHERE task_id='observe'""")
        conn.commit()
        with pytest.raises(ValueError, match="lease"):
            settle_terminal(owner, "observe", "scanner", 1)
        assert settle_terminal(owner, "observe", "scanner", 2) == {"released": 1}
        assert settle_terminal(owner, "observe", "scanner", 2) == {"released": 0}
        assert [
            v["change_id"]
            for v in conn.execute(f"SELECT change_id FROM {table} ORDER BY change_id")
        ] == ["b", "c"]


def test_registry_revision_notifies_only_committed_collection(configured):
    from psycopg import sql
    from management_common.portal.database import _database_schema
    from management_common.state.registry import StateDeclaration, install_notifications
    from management_portal.resources.state_declaration import REGISTRY_REVISION

    namespace = _database_schema("resource_registry")
    collection = relation("resource_registry", "registry_collections")
    with (
        psycopg.connect(configured.database_url) as writer,
        psycopg.connect(configured.database_url, autocommit=True) as listener,
    ):
        writer.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(namespace)))
        writer.execute(
            f"CREATE TABLE {collection}(collection text PRIMARY KEY,revision bigint)"
        )
        install_notifications(
            writer, [StateDeclaration("resource", notifications=(REGISTRY_REVISION,))]
        )
        writer.commit()
        listener.execute("LISTEN tfi_changes")
        with pytest.raises(RuntimeError), writer.transaction():
            writer.execute(f"INSERT INTO {collection} VALUES ('repo',1)")
            raise RuntimeError("abort")
        with writer.transaction():
            writer.execute(f"INSERT INTO {collection} VALUES ('article',2)")
        dispatch = next(listener.notifies(timeout=3, stop_after=1))
        assert dispatch.payload == namespace + ":registry:article:2"
        assert not list(listener.notifies(timeout=0.05, stop_after=1))

def test_resource_guard_checks_the_resource_kind(database_environment):
    from management_common.portal.database import _database_schema
    from management_portal.resources.deleted_identity_boundary import reject_deleted
    from management_portal.resources.directory.registrations import is_deleted

    schema = _database_schema("resource_registry")
    dsn, _ = database_environment
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        install_deletions(conn)
        deletions.record(conn, "user", "shared-name", cause="account-retired", deleted_by="supervisor")
        reject_deleted(conn, schema, ["shared-name"])
        assert not is_deleted("shared-name", connection=conn)
        deletions.record(conn, "project", "shared-name", cause="project-retired", deleted_by="owner")
        with pytest.raises(PermissionError):
            reject_deleted(conn, schema, ["shared-name"], kind="project")
        assert is_deleted("shared-name", connection=conn, kind="project")


def test_retiring_adapters_advances_only_the_changed_adapter(configured, monkeypatch):
    from management_portal.society_service.shared import resource_index_store as indexing
    from management_portal.resources.resource_index_records import ChangeSet
    from tests.support.resource_index_backend_test_support import _record

    from management_portal.resources.resource_types import ResourceTypeStateStore

    ResourceTypeStateStore().install()
    indexing.install_index_schema()
    store = indexing.IndexStore()
    first = "2026-12-01T00:00:00Z"
    last = "2026-12-02T00:00:00Z"
    monkeypatch.setattr(indexing, "utc_now_iso", lambda: first)
    store.mark_checked("empty", {})
    doc = _record("article_123456abcdef", "article", adapter="populated")
    store.apply(ChangeSet("populated", upserts=(doc,)))
    monkeypatch.setattr(indexing, "utc_now_iso", lambda: last)
    assert store.discard_inactive_adapters([])["deleted"] == 1
    with store.database.read() as conn:
        rows = conn.execute("SELECT adapter,content_changed_at,status_json FROM resource_index_adapters").fetchall()
    assert {r["adapter"]: (r["content_changed_at"], r["status_json"]) for r in rows} == {
        "empty": ("", None), "populated": (last, None),
    }


def test_scoped_retirement_uses_completed_journal_when_no_deadline_task_exists(configured):
    from management_common.tasks.schema import schema, install_schema
    from management_portal.resources.lifecycle_tasks import archive_completed_creation

    original = dict(operation_id='scoped-op', resource_id='Sample', actor='original-actor',
                    completed=True, aborted=False, created_at='2026-12-04T01:02:03Z')
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        conn.execute(f'CREATE SCHEMA {schema()}')
        install_schema(conn)
        with pytest.raises(ValueError, match='original task'):
            archive_completed_creation(conn, original)
        original['scope_id'] = 'original-scope'
        archive_completed_creation(conn, original)
        task = tasks.read_task(conn, 'resource-creation', original['operation_id'])
        assert (task['state'], task['actor'], task['subject']) == ('succeeded', 'original-actor', 'Sample')
        assert task['result_ref'] == {'creation': original, 'retired': True}
        with pytest.raises(ValueError, match='original task'):
            archive_completed_creation(conn, {**original, 'actor': 'other-actor'})


def test_permission_index_excludes_only_typed_deletions(configured):
    from management_portal.resources.permission_facts_adapter import _live_index_snapshot

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        install_deletions(conn)
        deletions.record(conn, "article", "retired", cause="cleanup", deleted_by="owner")
    other = {"resource_type": "project", "resource_id": "retired"}
    snapshot = {"revision": "r1", "records": [{"resource_type": "article", "resource_id": "retired"}, other]}
    assert _live_index_snapshot(lambda: snapshot) == {"revision": "r1", "records": [other]}
    assert len(snapshot["records"]) == 2


def test_resource_type_concurrent_first_update_is_versioned(configured):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from management_portal.resources.resource_types import ResourceTypeError, ResourceTypeStateStore

    state = ResourceTypeStateStore()
    state.install()
    start = Barrier(2)

    def update(actor):
        start.wait(timeout=10)
        try:
            return "applied", state.update("article", True, 0, actor)["version"]
        except ResourceTypeError as exc:
            assert exc.code == "instruction.version_conflict"
            return "conflict", exc.details["current_version"]

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(update, ("one", "two"))) == [("applied", 1), ("conflict", 1)]
    row = state.rows()["article"]
    assert row["version"] == 1 and row["updated_by"] in {"one", "two"}
