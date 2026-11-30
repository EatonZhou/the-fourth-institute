"""Mailbox Todo initialization uses the owner's current columns.

:module: isa.instructions
:design: decision_c54e68a82d7a
"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg.errors import UndefinedColumn

from management_portal.resources import mailbox_todos as todos
from management_common.domain_database import DomainDatabase


def cold_owner():
    return DomainDatabase("portal_ui", "mailbox_todos", todos.DDL)


def read_current_fields(owner):
    with owner.read() as connection:
        connection.execute(f"SELECT {todos.TODO_COLUMNS} FROM mailbox_todos LIMIT 0")


def test_installed_read_uses_current_fields_under_backup_lock():
    owner = cold_owner()
    owner.install()
    with ThreadPoolExecutor(max_workers=1) as pool, owner.database.transaction() as backup:
        backup.execute("LOCK TABLE mailbox_todos IN ACCESS SHARE MODE")
        pool.submit(read_current_fields, cold_owner()).result(timeout=5)


def test_incomplete_existing_table_reports_missing_column_without_rewrite():
    owner = cold_owner()
    with owner.database.install_schema() as connection:
        connection.execute("DROP TABLE IF EXISTS mailbox_todos")
        connection.execute("CREATE TABLE mailbox_todos (todo_id TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO mailbox_todos VALUES ('mailbox_todo_000000000001')")
    with pytest.raises(UndefinedColumn):
        read_current_fields(owner)
    with owner.database.read() as connection:
        row = connection.execute("SELECT * FROM mailbox_todos").fetchone()
        assert dict(row) == {"todo_id": "mailbox_todo_000000000001"}


def test_concurrent_explicit_install_creates_one_complete_table():
    owner = cold_owner()
    with owner.database.install_schema() as connection:
        connection.execute("DROP TABLE IF EXISTS mailbox_todos")
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(cold_owner().install) for _ in range(2)]
        for result in pending:
            result.result(timeout=5)
    with owner.database.transaction() as connection:
        row = connection.execute("""
            INSERT INTO mailbox_todos(todo_id,user_id,text,date,position,created_by,created_at,updated_at)
            VALUES ('mailbox_todo_000000000001','alice','item','2026-11-29',1,'alice',now(),now())
            RETURNING version,indent,completed,creation_fingerprint
        """).fetchone()
        assert dict(row) == dict(version=1, indent=0, completed=False, creation_fingerprint=None)
