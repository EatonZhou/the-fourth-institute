"""Shared reading state and offline upgrade against an isolated PostgreSQL namespace."""
import psycopg
import pytest
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.state import reads, deletions
from scripts.migrations.state_cutover_native import migrate, migrate_preferences, migrate_reads, verify
from tests.support.feature_storage_installation_support import configured, runtime  # noqa: F401


def test_history_mailbox_and_domain_maps(configured):
    ui = _database_schema("portal_ui")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as db:
        db.execute(f"CREATE SCHEMA {_database_schema('resource_registry')}")
        deletions.initialize(db)
        db.execute(f"CREATE SCHEMA {ui}")
        db.execute(f"SET LOCAL search_path TO {ui},pg_catalog")
        db.execute(reads.DDL)
        db.execute("ALTER TABLE conversation_states DROP COLUMN data")
        for key in ("notification:event:3","lineage-notification:L:event:3","resident:removed"):
            reads.set_position(db, "Alice", key, 8)
        reads.set_position(db, "removed", "wall:old", 1)
        deletions.record(db, "resident", "removed", cause="retire", deleted_by="tester")
        migrate_reads(db)
        migrate(db)
        verify(db)
        assert reads.get_position(db, "ALICE", "notification:site:event:3") == 8
        assert reads.get_position(db, "Alice", "notification:L:event:3") == 8
        assert reads.get_position(db, "alice", "resident:removed") is None
        assert reads.get_position(db, "removed", "wall:old") is None
        reads.merge_data(db,"@Alice","wall:P",{"seen":{"a":"a0"},"reviewed":{"a":"a0"}})
        reads.set_entry(db,"alice","wall:P","seen","b","b1")
        reads.set_entry(db,"Alice","wall:P","seen","a",None)
        assert reads.read_data(db,"ALICE","wall:P")=={"seen":{"b":"b1"},"reviewed":{"a":"a0"}}
        reads.alert(db, ["alice"], "resident:new", "message")
        reads.alert(db, ["alice"], "notice-board:p", "post:1", position=3)
        reads.set_position(db, "alice", "notice-board:p", 3)
        assert not reads.alert(db, ["alice"], "notice-board:p", "old", position=2)
    page = reads.mailbox_state("ALICE", ["notification:L:event:3"])
    assert set(page["rows"]) == {"resident:new","notification:L:event:3"}
    assert page["rows"]["resident:new"]["unread"]

def test_preferences_conflict_rolls_back(configured):
    ui = _database_schema("portal_ui")
    with psycopg.connect(configured.database_url) as db:
        db.execute(f"CREATE SCHEMA {ui}")
        db.execute(f"SET LOCAL search_path TO {ui}")
        db.execute("CREATE TABLE user_preferences(actor text PRIMARY KEY, preferences_json jsonb NOT NULL)")
        db.execute("""CREATE TABLE associations(actor text,namespace text,association_key text,value_json jsonb,
                    PRIMARY KEY(actor,namespace,association_key))""")
        db.execute("""INSERT INTO user_preferences VALUES ('Anne','{"color":"dark"}')""")
        db.execute("""INSERT INTO associations VALUES ('Anne','portal.preferences','current','{}')""")
        with pytest.raises(ValueError, match="conflicts"), db.transaction():
            migrate_preferences(db)
        assert db.execute("SELECT count(*) FROM user_preferences").fetchone()[0] == 1
        db.execute("DELETE FROM associations")
        migrate_preferences(db)
        migrate_preferences(db)
        assert db.execute("SELECT actor,value_json FROM associations").fetchall() == [('Anne',{'color':'dark'})]


def test_workbench_migration_uses_configured_schema_and_replays(configured):
    from scripts.migrations import state_cutover_native_workbench as workbench

    schema = _database_schema("workbenches")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as db:
        db.execute(f"CREATE SCHEMA {schema}")
        db.execute(f"SET LOCAL search_path TO {schema}")
        db.execute("""
            CREATE TABLE apps (id text primary key, revision int, published int);
            CREATE TABLE versions (app_id text,revision int);
            CREATE TABLE page_packages (app_id text,revision int,manifest jsonb,panels jsonb);
            CREATE TABLE application_packages (app_id text,revision int,application jsonb,build text);
            CREATE TABLE projects (app_id text,revision int,project_id text);
            CREATE TABLE native_entrypoints (app_id text,name text);
            CREATE TABLE preferences (actor text,app_id text,data jsonb);
            INSERT INTO apps VALUES ('app',4,1);
            INSERT INTO versions SELECT 'app',generate_series(1,4);
            INSERT INTO projects VALUES ('app',4,'project');
            INSERT INTO native_entrypoints VALUES ('app','studio');
        """)
        db.execute("SET LOCAL search_path TO pg_catalog")
        workbench.migrate(db)
        workbench.migrate(db)
        workbench.verify(db)
        versions = db.execute(f"SELECT revision,project_ids FROM {schema}.versions ORDER BY revision").fetchall()
        assert versions == [
            {"revision": 1, "project_ids": []},
            {"revision": 3, "project_ids": []},
            {"revision": 4, "project_ids": ["project"]},
        ]
        assert db.execute(f"SELECT native_entrypoint FROM {schema}.apps").fetchone()["native_entrypoint"] == "studio"
