"""Explicit, reversible attachment of legacy account-usage tables as partitions.

Prepare is online: the legacy tables stay writable while fixed service columns,
validated checks, concurrent unique indexes and empty partitioned parents are
prepared. Activate is a short lock-timeout transaction. It attaches the same
physical relations and publishes the routing row atomically. Rollback detaches
those same relations; it never copies or restores a stale snapshot.
"""
from __future__ import annotations

from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row

from management_common.portal.database import portal_database, portal_database_url, _database_schema
from .usage_store import AccountUsageStore


SERVICE = "execution"
_TABLES = {
    "accounts": (
        "provider TEXT NOT NULL, account_id TEXT NOT NULL, observed_at TIMESTAMPTZ NOT NULL, service TEXT NOT NULL",
        "provider, account_id, observed_at, service",
        "service, provider, account_id",
    ),
    "daily_usage": (
        "provider TEXT NOT NULL, account_id TEXT NOT NULL, day DATE NOT NULL, tokens BIGINT NOT NULL, "
        "observed_at TIMESTAMPTZ NOT NULL, service TEXT NOT NULL",
        "provider, account_id, day, tokens, observed_at, service",
        "service, provider, account_id, day",
    ),
}


def _schemas():
    return (_database_schema("execution_account_usage"), _database_schema("execution_accounts"))


def _qualified(schema, relation):
    # _database_schema only returns validated lowercase PostgreSQL identifiers.
    return f'"{schema}"."{relation}"'


def _set_lock_timeout(connection, timeout):
    connection.execute("SELECT set_config('lock_timeout', %s, true)", (str(timeout),))


def _index_state(connection, schema, name):
    return connection.execute(
        "SELECT i.indisvalid FROM pg_catalog.pg_index i "
        "JOIN pg_catalog.pg_class c ON c.oid=i.indexrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname=%s AND c.relname=%s", (schema, name),
    ).fetchone()


@contextmanager
def _autocommit_connection():
    # PostgreSQL requires CREATE/DROP INDEX CONCURRENTLY outside a transaction.
    with psycopg.connect(portal_database_url(), autocommit=True, row_factory=dict_row) as connection:
        yield connection


def _ensure_concurrent_index(schema, table, index, columns):
    with _autocommit_connection() as connection:
        state = _index_state(connection, schema, index)
    if state is not None and state["indisvalid"]:
        return
    if state is not None:
        # CREATE INDEX CONCURRENTLY can leave an invalid shell on cancellation.
        with _autocommit_connection() as connection:
            connection.execute(f"DROP INDEX CONCURRENTLY {_qualified(schema, index)}")
    with _autocommit_connection() as connection:
        connection.execute(
            f'CREATE UNIQUE INDEX CONCURRENTLY "{index}" '
            f"ON {_qualified(schema, table)} ({columns})"
        )
    with _autocommit_connection() as connection:
        state = _index_state(connection, schema, index)
        if state is None or not state["indisvalid"]:
            raise RuntimeError(f"usage migration index {schema}.{index} is not valid")


def _record_digest(connection, relation, *, partitioned=False):
    table = _qualified(*relation)
    where = " WHERE service='execution'" if partitioned else ""
    if relation[1] == "accounts":
        row = connection.execute(
            "SELECT count(*)::bigint AS n, coalesce(bit_xor(hashtextextended("
            "concat_ws(E'\\x1f',provider,account_id,observed_at::text),0)),0) AS h FROM "
            + table + where
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT count(*)::bigint AS n, coalesce(bit_xor(hashtextextended("
            "concat_ws(E'\\x1f',provider,account_id,day::text,tokens::text,observed_at::text),0)),0) AS h FROM "
            + table + where
        ).fetchone()
    return (row["n"], row["h"])


def prepare_usage_partition_migration(*, lock_timeout="2s"):
    """Prepare columns/indexes/parents online; no rows are copied or rewritten."""
    AccountUsageStore().install()
    legacy_schema, owner_schema = _schemas()
    legacy = portal_database(schema="execution_account_usage")
    owner = portal_database(schema="execution_accounts")
    before = {}
    for table, (_columns, _names, key) in _TABLES.items():
        child_index = f"{table}_execution_partition_key"
        with legacy.transaction() as connection:
            _set_lock_timeout(connection, lock_timeout)
            before[table] = _record_digest(connection, (legacy_schema, table))
            columns = {row["column_name"] for row in connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name=%s", (legacy_schema, table),
            )}
            if "service" not in columns:
                connection.execute(
                    f"ALTER TABLE {_qualified(legacy_schema, table)} "
                    "ADD COLUMN service TEXT NOT NULL DEFAULT 'execution'"
                )
            else:
                default = connection.execute(
                    "SELECT column_default FROM information_schema.columns WHERE table_schema=%s "
                    "AND table_name=%s AND column_name='service'", (legacy_schema, table),
                ).fetchone()
                if default is None or "execution" not in str(default["column_default"]):
                    raise RuntimeError(f"{legacy_schema}.{table}.service has an unexpected default")
            constraint = f"{table}_service_execution_check"
            constraint_row = connection.execute(
                "SELECT c.convalidated FROM pg_catalog.pg_constraint c JOIN pg_catalog.pg_class t ON t.oid=c.conrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace "
                "WHERE n.nspname=%s AND t.relname=%s AND c.conname=%s",
                (legacy_schema, table, constraint),
            ).fetchone()
            if constraint_row is None:
                connection.execute(
                    f"ALTER TABLE {_qualified(legacy_schema, table)} ADD CONSTRAINT \"{constraint}\" "
                    "CHECK (service='execution') NOT VALID"
                )
            if constraint_row is None or not constraint_row["convalidated"]:
                connection.execute(
                    f"ALTER TABLE {_qualified(legacy_schema, table)} VALIDATE CONSTRAINT \"{constraint}\""
                )
        _ensure_concurrent_index(legacy_schema, table, child_index, key)
    with owner.install_schema() as connection:
        for table, (columns, _names, _key) in _TABLES.items():
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {_qualified(owner_schema, table)} ({columns}) "
                "PARTITION BY LIST(service)"
            )
            kind = connection.execute(
                "SELECT c.relkind FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                "ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=%s",
                (owner_schema, table),
            ).fetchone()
            if kind is None or kind["relkind"] != "p":
                raise RuntimeError(f"{owner_schema}.{table} is not the expected partitioned parent")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS account_usage_partition_state ("
            "singleton SMALLINT PRIMARY KEY CHECK(singleton=1), status TEXT NOT NULL CHECK(status='active'))"
        )
    return {"legacy_schema": legacy_schema, "owner_schema": owner_schema, "before": before}


def activate_usage_partition_migration(*, lock_timeout="2s"):
    """Attach both old physical tables and atomically activate new parent routing."""
    legacy_schema, owner_schema = _schemas()
    owner = portal_database(schema="execution_accounts")
    with owner.transaction() as connection:
        _set_lock_timeout(connection, lock_timeout)
        for table, (_columns, _names, _key) in _TABLES.items():
            child = _qualified(legacy_schema, table)
            parent = _qualified(owner_schema, table)
            attached = connection.execute(
                "SELECT 1 FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class p ON p.oid=i.inhparent "
                "JOIN pg_catalog.pg_namespace n ON n.oid=p.relnamespace JOIN pg_catalog.pg_class c ON c.oid=i.inhrelid "
                "JOIN pg_catalog.pg_namespace cn ON cn.oid=c.relnamespace "
                "WHERE n.nspname=%s AND p.relname=%s AND cn.nspname=%s AND c.relname=%s",
                (owner_schema, table, legacy_schema, table),
            ).fetchone()
            if not attached:
                connection.execute(f"ALTER TABLE {parent} ATTACH PARTITION {child} FOR VALUES IN ('execution')")
            parent_index = f"{table}_pkey"
            child_index = f"{table}_execution_partition_key"
            connection.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS \"{parent_index}\" ON ONLY {parent} ({_TABLES[table][2]})"
            )
            attached_index = connection.execute(
                "SELECT 1 FROM pg_catalog.pg_inherits i JOIN pg_catalog.pg_class p ON p.oid=i.inhparent "
                "JOIN pg_catalog.pg_namespace n ON n.oid=p.relnamespace JOIN pg_catalog.pg_class c ON c.oid=i.inhrelid "
                "JOIN pg_catalog.pg_namespace cn ON cn.oid=c.relnamespace "
                "WHERE n.nspname=%s AND p.relname=%s AND cn.nspname=%s AND c.relname=%s",
                (owner_schema, parent_index, legacy_schema, child_index),
            ).fetchone()
            if not attached_index:
                connection.execute(
                    f"ALTER INDEX {_qualified(owner_schema, parent_index)} ATTACH PARTITION "
                    f"{_qualified(legacy_schema, child_index)}"
                )
        connection.execute(
            "INSERT INTO account_usage_partition_state(singleton,status) VALUES(1,'active') "
            "ON CONFLICT(singleton) DO UPDATE SET status='active'"
        )
    result = readback_usage_partition_migration()
    if not result["indexes_valid"] or not result["digest_matches"]:
        raise RuntimeError("usage partition migration readback failed")
    return result


def readback_usage_partition_migration():
    legacy_schema, owner_schema = _schemas()
    legacy = portal_database(schema="execution_account_usage")
    marker = _qualified(owner_schema, "account_usage_partition_state")
    # Parent and legacy writers remain live. Compare the two physical
    # addresses using one snapshot so an intervening commit cannot skew it.
    with legacy.readonly_snapshot() as connection:
        if connection.execute("SELECT to_regclass(%s)", (marker,)).fetchone()[0] is None:
            return {"active": False}
        state = connection.execute(f"SELECT status FROM {marker} WHERE singleton=1").fetchone()
        if state is None or state["status"] != "active":
            return {"active": False}
        details, indexes_valid, matches = {}, True, True
        for table in _TABLES:
            details[table] = {
                "parent_oid": connection.execute("SELECT %s::regclass::oid", (f'{owner_schema}.{table}',)).fetchone()[0],
                "child_oid": connection.execute("SELECT %s::regclass::oid", (f'{legacy_schema}.{table}',)).fetchone()[0],
                "attached": connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_inherits WHERE inhparent=%s::regclass AND inhrelid=%s::regclass)",
                    (f'{owner_schema}.{table}', f'{legacy_schema}.{table}'),
                ).fetchone()[0],
            }
            parent_index = f"{table}_pkey"
            details[table]["index_valid"] = connection.execute(
                "SELECT i.indisvalid FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class c ON c.oid=i.indexrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=%s",
                (owner_schema, parent_index),
            ).fetchone()[0]
            child_index = f"{table}_execution_partition_key"
            details[table]["child_index_valid"] = _index_state(connection, legacy_schema, child_index)["indisvalid"]
            details[table]["service_rows_valid"] = connection.execute(
                f"SELECT NOT EXISTS (SELECT 1 FROM {_qualified(legacy_schema, table)} WHERE service IS DISTINCT FROM 'execution')"
            ).fetchone()[0]
            details[table]["service_check_valid"] = connection.execute(
                "SELECT coalesce(bool_and(c.convalidated),false) FROM pg_catalog.pg_constraint c "
                "JOIN pg_catalog.pg_class t ON t.oid=c.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace "
                "WHERE n.nspname=%s AND t.relname=%s AND c.conname=%s",
                (legacy_schema, table, f"{table}_service_execution_check"),
            ).fetchone()[0]
            details[table]["legacy_primary_key_valid"] = connection.execute(
                "SELECT coalesce(bool_or(c.contype='p' AND i.indisvalid),false) FROM pg_catalog.pg_constraint c "
                "JOIN pg_catalog.pg_class t ON t.oid=c.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace "
                "LEFT JOIN pg_catalog.pg_index i ON i.indexrelid=c.conindid "
                "WHERE n.nspname=%s AND t.relname=%s",
                (legacy_schema, table),
            ).fetchone()[0]
            indexes_valid &= (details[table]["index_valid"] and details[table]["child_index_valid"]
                              and details[table]["legacy_primary_key_valid"])
            matches &= details[table]["service_rows_valid"] and details[table]["service_check_valid"]
            parent_digest = _record_digest(connection, (owner_schema, table), partitioned=True)
            child_digest = _record_digest(connection, (legacy_schema, table))
            details[table]["digest"] = parent_digest
            matches &= parent_digest == child_digest
        return {"active": True, "tables": details, "indexes_valid": indexes_valid, "digest_matches": matches}


def rollback_usage_partition_migration(*, lock_timeout="2s"):
    """Return routing to legacy addresses and detach, preserving all physical rows."""
    legacy_schema, owner_schema = _schemas()
    owner = portal_database(schema="execution_accounts")
    with owner.transaction() as connection:
        _set_lock_timeout(connection, lock_timeout)
        # Deleting the row conflicts with compatible writers' FOR SHARE route lock.
        connection.execute("DELETE FROM account_usage_partition_state WHERE singleton=1")
        for table in reversed(tuple(_TABLES)):
            attached = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_inherits WHERE inhparent=%s::regclass AND inhrelid=%s::regclass)",
                (f'{owner_schema}.{table}', f'{legacy_schema}.{table}'),
            ).fetchone()[0]
            if attached:
                connection.execute(
                    f"ALTER TABLE {_qualified(owner_schema, table)} DETACH PARTITION {_qualified(legacy_schema, table)}"
                )
            connection.execute(f"DROP TABLE IF EXISTS {_qualified(owner_schema, table)}")
    return {"active": False, "legacy_rows_preserved": True}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "activate", "readback", "rollback"))
    parser.add_argument("--lock-timeout", default="2s")
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare_usage_partition_migration(lock_timeout=args.lock_timeout)
    elif args.action == "activate":
        result = activate_usage_partition_migration(lock_timeout=args.lock_timeout)
    elif args.action == "rollback":
        result = rollback_usage_partition_migration(lock_timeout=args.lock_timeout)
    else:
        result = readback_usage_partition_migration()
    print(json.dumps(result, sort_keys=True, default=str))
