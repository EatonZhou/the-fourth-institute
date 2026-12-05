"""Transient receipts, scoped to the producing execution and actor."""
from management_common.portal.database import _database_schema


def table():
    return f'"{_database_schema("resource_registry")}".content_changes'


def install(db):
    with db.install_schema() as conn:
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {table()} (
            ordinal bigserial PRIMARY KEY, change_id text NOT NULL UNIQUE, execution_id text NOT NULL,
            actor text NOT NULL, payload jsonb COMPRESSION lz4 NOT NULL)""")
        conn.execute(f"CREATE INDEX IF NOT EXISTS content_changes_execution ON {table()} (execution_id,actor,ordinal)")
