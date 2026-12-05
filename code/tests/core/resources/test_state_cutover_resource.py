"""Resource owner cutover against a namespaced, disposable PostgreSQL database."""

import psycopg
from psycopg.rows import dict_row
import pytest

from management_common.state import deletions
from management_common.tasks import store as tasks
from scripts.migrations import state_cutover_resource as cutover
from tests.support.feature_storage_installation_support import configured, database_environment, runtime


def test_registration_and_deleted_replay(configured):
    from management_portal.resources.registration import ResourceRegistrationStore

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.migrate(conn)
        cutover.verify(conn)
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


def test_ledger_upgrade_preserves_ids_and_rollback(configured):
    with psycopg.connect(
        configured.database_url, row_factory=dict_row, autocommit=True
    ) as conn:
        from management_common.portal.database import _database_schema
        from psycopg import sql

        with conn.transaction():
            conn.execute(
                sql.SQL("CREATE SCHEMA {}").format(
                    sql.Identifier(_database_schema("resource_registry"))
                )
            )
            conn.execute(
                f"CREATE TABLE {deletions.table()}(resource_id text PRIMARY KEY)"
            )
            conn.execute(
                f"INSERT INTO {deletions.table()} VALUES('workspace_123456789abc'),('My Project')"
            )
        with pytest.raises(RuntimeError, match="rollback"):
            with conn.transaction():
                cutover.migrate(conn)
                raise RuntimeError("rollback")
        with conn.transaction():
            assert cutover.columns(conn.cursor(), deletions.table()) == {"resource_id"}
            assert {row["resource_id"] for row in conn.execute(f"SELECT resource_id FROM {deletions.table()}")} == {
                "workspace_123456789abc", "My Project"
            }
            cutover.migrate(conn)
            cutover.migrate(conn)
            cutover.verify(conn)
            assert not cutover.exists(conn.cursor(), cutover.rel("resource_registry", "current_resource_documents"))
            assert (
                deletions.get(conn, "workspace", "workspace_123456789abc")["deleted_at"]
                is None
            )
            assert deletions.get(conn, "project", "My Project")["deleted_by"] == ""


def test_workspace_cutover_refuses_foreign_keys_and_keeps_provenance(configured):
    from management_common.portal.database import _database_schema
    from psycopg import sql

    with psycopg.connect(
        configured.database_url, row_factory=dict_row, autocommit=True
    ) as conn:
        w = cutover.rel("workspace", "workspaces")
        with conn.transaction():
            conn.execute(
                sql.SQL("CREATE SCHEMA {}").format(
                    sql.Identifier(_database_schema("workspace"))
                )
            )
            conn.execute(f"""CREATE TABLE {w}(workspace_id text PRIMARY KEY,title text,owner_id text,
            deleted_at timestamptz,deleted_by text)""")
            conn.execute(
                f"INSERT INTO {w} VALUES('keep','Keep','owner',NULL,NULL),('retired','Retired','owner',now(),'original')"
            )
            conn.execute(
                f"CREATE TEMP TABLE guarded(id text REFERENCES {w}(workspace_id))".replace(
                    "TEMP TABLE guarded", f"TABLE {cutover.rel('workspace', 'guarded')}"
                )
            )
        with pytest.raises(ValueError, match="foreign keys"):
            with conn.transaction():
                cutover.migrate(conn)
        assert conn.execute(f"SELECT count(*) AS n FROM {w}").fetchone()["n"] == 2
        with conn.transaction():
            conn.execute(f"DROP TABLE {cutover.rel('workspace', 'guarded')}")
            cutover.migrate(conn)
            assert conn.execute(f"SELECT workspace_id FROM {w}").fetchall() == [
                {"workspace_id": "keep"}
            ]
            deletion = deletions.get(conn, "workspace", "retired")
            assert (
                deletion["title"],
                deletion["owner_id"],
                deletion["deleted_by"],
            ) == ("Retired", "owner", "original")
            cutover.verify(conn)


def test_retention_uses_terminal_confirmation_of_same_actor(configured):
    from management_common.tasks.schema import schema, install_schema
    from psycopg.types.json import Jsonb

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        t = cutover.rel("resource_registry", "content_changes")
        conn.execute(
            f"CREATE TABLE {t}(execution_id text, actor text, change_id text PRIMARY KEY)"
        )
        conn.execute(
            f"INSERT INTO {t} VALUES ('run','a','first'),('run','b','other-actor'),('live','a','pending')"
        )
        jobs = schema() + ".tasks"
        conn.execute(
            f"""INSERT INTO {jobs}(kind,task_id,actor,owner_service,payload,state,ended_at,deadline_at)
            VALUES ('society.resident_terminal','terminal','a','SocietyService',%s,'failed',now(),now())""",
            (
                Jsonb(
                    dict(
                        observer="resource_changes",
                        execution_id="run",
                        fact={"resident_id": "a"},
                    )
                ),
            ),
        )
        cutover.migrate(conn)
        assert {r["change_id"] for r in conn.execute(f"SELECT change_id FROM {t}")} == {
            "other-actor",
            "pending",
        }


def test_cleanup_groups_frozen_paths_and_fences_article_reuse(configured):
    from management_portal.resources.directory.registrations import record_removal
    from management_common.tasks.schema import schema, install_schema

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        record_removal(conn, "article", "article_1234567890ab", actor="owner")
        record_removal(conn, "article", "article_1234567890ac", actor="owner")
        identity = "article_1234567890ab"
        plan = {"preserved_paths": ["keep"], "cleanup_roots": []}
        deletions.freeze_directory(conn, identity, "directory-key", plan)
        assert deletions.directory_plan(conn, identity) == {
            "root": "directory-key",
            "plan": plan,
        }
        with pytest.raises(ValueError, match="cleanup"):
            deletions.reuse(conn, "article", identity)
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
        assert deletions.reuse(conn, "article", identity)
        assert deletions.get(conn, "article", "article_1234567890ac")


def test_project_reuse_checks_scope_and_original_deletion_receipt(database_environment):
    from management_common.tasks.schema import install_schema, schema
    from management_portal.resources.project_deletion_effects import (
        freeze,
        receipt_for_actor,
    )
    from psycopg import sql

    project = "repeatable project"
    cause = "generation-one"
    actor = "deleter"
    dsn, _ = database_environment
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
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
        scope = cutover.rel("resource_lifecycle", "scopes")
        alloc = cutover.rel("resource_lifecycle", "allocations")
        from management_common.portal.database import _database_schema

        conn.execute(
            sql.SQL("CREATE SCHEMA {}").format(
                sql.Identifier(_database_schema("resource_lifecycle"))
            )
        )
        conn.execute(f"CREATE TABLE {scope}(id text PRIMARY KEY,state text NOT NULL)")
        conn.execute(
            f"CREATE TABLE {alloc}(resource_id text PRIMARY KEY,scope_id text REFERENCES {scope}(id),released boolean)"
        )
        conn.execute(f"INSERT INTO {scope} VALUES ('original','open')")
        conn.execute(f"INSERT INTO {alloc} VALUES (%s,'original',true)", (project,))
        conn.commit()
        assert receipt_for_actor(project, "another") is None
        assert receipt_for_actor(project, actor)["effects"]["status"] == "pending"
        conn.execute(
            f"UPDATE {schema()}.tasks SET state='succeeded',ended_at=now() WHERE task_id=%s",
            (cause,),
        )
        with pytest.raises(ValueError, match="scope"):
            deletions.reuse(conn, "project", project)
        conn.execute(f"UPDATE {scope} SET state='complete'")
        assert deletions.reuse(conn, "project", project)
        assert not conn.execute(f"SELECT 1 FROM {alloc}").fetchone()
        history = tasks.read_task(conn, "deletion-cleanup.society", cause)
        assert history["payload"]["project"] == receipt and history["actor"] == actor


def test_backfill_ai_backend_scopes_rejects_disagreeing_owner(configured):
    from psycopg.types.json import Jsonb
    from management_common.portal.database import _database_schema
    from management_portal.resources.registry_import import create_record_table

    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        generic = cutover.rel("resource_registry", "registry_documents")
        conn.execute(
            f"CREATE TABLE {generic}(collection text,document_id text,revision bigint,document_json jsonb)"
        )
        target = create_record_table(
            conn,
            _database_schema("resource_registry"),
            "aibackend",
            "aibackend_records",
        )
        facts = {"grantees": ["agent-a", "agent-b"], "key_ref": "isolated-test"}
        conn.execute(
            f"INSERT INTO {generic} VALUES ('aibackend','one',17,%s)", (Jsonb(facts),)
        )
        conn.execute(
            f"INSERT INTO {target} VALUES ('aibackend','one',13,%s)", (Jsonb({}),)
        )
        with (
            pytest.raises(ValueError, match="Conflicting AI backend"),
            conn.transaction(),
        ):
            cutover.migrate(conn)
        assert (
            conn.execute(f"SELECT document_json FROM {generic}").fetchone()[
                "document_json"
            ]
            == facts
        )
        conn.execute(f"DELETE FROM {target}")
        cutover.migrate(conn)
        assert conn.execute(
            f"SELECT revision,document_json FROM {target}"
        ).fetchone() == dict(revision=17, document_json=facts)


def test_expired_confirmation_requires_own_lease_and_leaves_other_receipts(configured):
    from management_common.tasks.schema import install_schema, schema
    from management_portal.resources.content_changes import ContentChangeStore
    from management_portal.resources.content_retention import settle_terminal

    owner = ContentChangeStore()
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        conn.execute(f"CREATE SCHEMA {schema()}")
        install_schema(conn)
        table = cutover.rel("resource_registry", "content_changes")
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
    collection = cutover.rel("resource_registry", "registry_collections")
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

def test_resource_guard_checks_the_resource_kind(configured):
    from management_common.portal.database import _database_schema
    from management_portal.resources.deleted_identity_boundary import reject_deleted
    from management_portal.resources.directory.registrations import is_deleted

    schema = _database_schema("resource_registry")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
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
    monkeypatch.setattr(indexing, "_now_iso", lambda: first)
    store.mark_checked("empty", {})
    doc = _record("article_123456abcdef", "article", adapter="populated")
    store.apply(ChangeSet("populated", upserts=(doc,)))
    monkeypatch.setattr(indexing, "_now_iso", lambda: last)
    assert store.discard_inactive_adapters([])["deleted"] == 1
    with store.database.read() as conn:
        rows = conn.execute("SELECT adapter,content_changed_at,status_json FROM resource_index_adapters").fetchall()
    assert {r["adapter"]: (r["content_changed_at"], r["status_json"]) for r in rows} == {
        "empty": ("", None), "populated": (last, None),
    }


def test_retired_creation_transfer_preserves_original_snapshot(configured):
    from management_common.portal.database import _database_schema
    from management_common.tasks.schema import schema, install_schema
    from psycopg import sql
    from psycopg.types.json import Jsonb

    original = dict(operation_id='op', resource_id='SameName', actor='alice', completed=True,
                    aborted=False, created_at='2026-12-04T00:00:00Z', artifacts=[{'path': 'old/file'}])
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(_database_schema('resource_registry'))))
        conn.execute(f'CREATE SCHEMA {schema()}')
        install_schema(conn)
        legacy = cutover.rel('resource_registry', 'retired_creation_records')
        conn.execute(f'CREATE TABLE {legacy}(document_id text PRIMARY KEY, document_json jsonb NOT NULL)')
        conn.execute(f'INSERT INTO {legacy} VALUES (%s,%s)', ('op', Jsonb(original)))
        tasks.enqueue(conn, kind='resource-creation', task_id='op', actor='alice', subject='SameName', payload={})
        with pytest.raises(ValueError, match='completed owner task'):
            cutover._retired_creations(conn.cursor())
        conn.execute(f"UPDATE {schema()}.tasks SET state='succeeded',ended_at=now() WHERE task_id='op'")
        for _ in range(2):
            cutover._retired_creations(conn.cursor())
        row = tasks.read_task(conn, 'resource-creation', 'op')
        assert row['actor'] == 'alice' and row['subject'] == 'SameName'
        assert row['result_ref'] == {'retired': True, 'creation': original}
        conn.execute(f'UPDATE {legacy} SET document_json=%s', (Jsonb({**original, 'artifacts': []}),))
        with pytest.raises(ValueError, match='conflicting'):
            cutover._retired_creations(conn.cursor())
        assert tasks.read_task(conn, 'resource-creation', 'op')['result_ref'] == row['result_ref']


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
