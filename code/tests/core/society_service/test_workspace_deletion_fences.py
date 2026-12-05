"""Workspace binding and move fences on an isolated database."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest



@pytest.fixture
def workspace_schema():
    schema = "society_binding_" + uuid4().hex
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
        try:
            yield conn
        finally:
            conn.rollback()


def test_workspace_fences_enforce_typed_deletion_and_keep_move_reservations(workspace_schema, monkeypatch):
    from management_portal.society_service import workspace_dependencies
    from psycopg.errors import CheckViolation

    conn = workspace_schema
    schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    monkeypatch.setattr(workspace_dependencies, "_database_schema", lambda _: schema)
    conn.execute("""CREATE TABLE residents(resident_id text PRIMARY KEY, owned_workspace_id text);
                    CREATE TABLE workspaces(workspace_id text PRIMARY KEY);
                    CREATE TABLE resident_workspace_bindings(resident_id text REFERENCES residents ON DELETE CASCADE, workspace_id text);
                    CREATE TABLE deleted_identities(kind text,resource_id text,PRIMARY KEY(kind,resource_id));
                    INSERT INTO workspaces VALUES ('w');
                    INSERT INTO deleted_identities VALUES ('other','w')""")
    with conn.cursor(row_factory=dict_row) as cur:
        workspace_dependencies.install_workspace_binding_fence(cur)
        workspace_dependencies.install_workspace_move_fence(cur)
    conn.execute("INSERT INTO residents VALUES ('r','w')")
    conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','w')")
    conn.execute("INSERT INTO deleted_identities VALUES ('workspace','w')")
    with pytest.raises(CheckViolation), conn.transaction():
        conn.execute("INSERT INTO residents VALUES ('r2','w')")
    with pytest.raises(CheckViolation), conn.transaction():
        conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','missing')")
    conn.execute("INSERT INTO workspaces VALUES ('w2')")
    conn.execute("""INSERT INTO workspace_move_scopes VALUES ('move',ARRAY['w2'],'[]')""")
    with pytest.raises(CheckViolation, match="reserved for directory move"), conn.transaction():
        conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','w2')")
    conn.execute("DELETE FROM residents WHERE resident_id='r'")
    assert not conn.execute("SELECT 1 FROM resident_workspace_bindings").fetchone()
