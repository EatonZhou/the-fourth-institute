"""Rolling, owner-local migration for the two F5 Harness storage packages.

The legacy physical tables remain writable/readable for old binaries. A
transactional trigger mirror makes ``harness_evolution`` canonical for current
writers while mixed versions are live. Rollback copies the latest canonical
rows back before removing the mirror; it never restores a stale backup over
newer state.
"""
from __future__ import annotations

from dataclasses import dataclass

from psycopg import sql

from management_common.postgres.database import atomic_transaction
from management_common.portal.database import portal_database

from .auto_policy import HarnessAutoPolicyStateStore
from .effectiveness import HarnessEffectivenessStore
from .evolution import HarnessEvolutionStore


@dataclass(frozen=True)
class _Table:
    name: str
    key: str
    version: str


_AUTO = (_Table("harness_auto_policy_state", "scope", "updated_at"),)
_EFFECTIVENESS = (
    _Table("harness_strategy_observations", "execution_id", "recorded_at"),
    _Table("harness_quality_labels", "execution_id", "updated_at"),
)
_PACKAGES = (("auto-policy", _AUTO), ("effectiveness", _EFFECTIVENESS))
_CANONICAL = "harness_evolution"
_BACKUP = "harness_evolution_backup"


def _schema(name: str) -> str:
    # portal_database() validates schema identifiers and applies test namespaces.
    return portal_database(schema=name).schema


def _omit_snapshot_query_indexes(connection, schema, table):
    """Keep keys and other copied indexes on the immutable first-deployment image."""
    definitions = {
        "legacy_harness_auto_policy_state": ["USING btree (updated_at)"],
        "legacy_harness_strategy_observations": [
            "USING btree (load_family, production_variant, recorded_at)",
            "USING btree (scope, provider, load_family, recorded_at DESC)",
        ],
    }.get(table)
    if not definitions:
        return
    rows = connection.execute(
        "SELECT idx.relname FROM pg_index i JOIN pg_class idx ON idx.oid=i.indexrelid "
        "WHERE i.indrelid=to_regclass(%s) AND NOT i.indisunique AND NOT i.indisexclusion "
        "AND substring(pg_get_indexdef(idx.oid) FROM 'USING .*$')=ANY(%s)",
        (f'"{schema}"."{table}"', definitions),
    ).fetchall()
    for (name,) in rows:
        connection.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(schema, name)))


def _columns(connection, schema: str, table: str) -> list[tuple[str, str, str | None, bool]]:
    return connection.execute(
        "SELECT column_name,format_type(a.atttypid,a.atttypmod),column_default,is_nullable='NO' "
        "FROM information_schema.columns c JOIN pg_namespace n ON n.nspname=c.table_schema "
        "JOIN pg_class r ON r.relnamespace=n.oid AND r.relname=c.table_name "
        "JOIN pg_attribute a ON a.attrelid=r.oid AND a.attname=c.column_name "
        "WHERE c.table_schema=%s AND c.table_name=%s AND a.attnum>0 AND NOT a.attisdropped "
        "ORDER BY a.attnum", (schema, table),
    ).fetchall()


def _ensure_legacy_columns(connection, old: str, canonical: str, table: str) -> None:
    old_columns = {row[0] for row in _columns(connection, old, table)}
    for name, sql_type, default, not_null in _columns(connection, canonical, table):
        if name in old_columns:
            continue
        # New columns unknown to old binaries must be insertable by those
        # binaries. The canonical DDL's default is retained; nullable columns
        # remain nullable on the mirror.
        statement = f'ALTER TABLE "{old}"."{table}" ADD COLUMN "{name}" {sql_type}'
        if default:
            statement += f" DEFAULT {default}"
        elif not_null:
            raise RuntimeError(f"No compatibility default for {table}.{name}")
        connection.execute(statement)
        if not_null:
            connection.execute(f'ALTER TABLE "{old}"."{table}" ALTER COLUMN "{name}" SET NOT NULL')


def _transfer_columns(connection, source, destination, table, prefix=""):
    source_types = {column: kind for column, kind, _, _ in _columns(connection, source, table)}
    dest_types = {column: kind for column, kind, _, _ in _columns(connection, destination, table)}
    if source_types.keys() != dest_types.keys():
        raise RuntimeError(f"Unmapped Harness columns in {table}")
    expressions = []
    for name, kind in dest_types.items():
        expression = f'{prefix}"{name}"'
        if source_types[name] != kind:
            if table != "harness_strategy_observations" or name not in (
                "provider_latency_observed", "queue_wait_observed"
            ):
                raise RuntimeError(f"Unsupported Harness column type for {table}.{name}")
            if (source_types[name], kind) == ("bigint", "boolean"):
                # PostgreSQL's boolean input accepts "0" and "1" and rejects other integers.
                expression += "::text::boolean"
            elif (source_types[name], kind) == ("boolean", "bigint"):
                expression += "::integer::bigint"
            else:
                raise RuntimeError(f"Unsupported Harness flag type for {table}.{name}")
        expressions.append(expression)
    return list(dest_types), ",".join(expressions)


def _upsert_sql(connection, source, schema, table, key):
    columns, values = _transfer_columns(connection, source, schema, table, "($1).")
    names = ",".join(f'"{name}"' for name in columns)
    updates = ",".join(f'"{name}"=EXCLUDED."{name}"' for name in columns if name != key)
    return (
        f'INSERT INTO "{schema}"."{table}" ({names}) VALUES ({values}) '
        f'ON CONFLICT ("{key}") DO UPDATE SET {updates}'
    )


def _create_mirror(connection, old: str, canonical: str, table: _Table, lock_name: str) -> None:
    function = f"f5_sync_{table.name}"
    lock_function = f"f5_lock_{table.name}"
    canonical_upsert = _upsert_sql(connection, old, canonical, table.name, table.key).replace("'", "''")
    old_upsert = _upsert_sql(connection, canonical, old, table.name, table.key).replace("'", "''")
    connection.execute(
        f'''CREATE OR REPLACE FUNCTION "{canonical}"."{lock_function}"() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
          PERFORM pg_advisory_xact_lock(hashtextextended('{lock_name}',0));
          RETURN NULL;
        END $$'''
    )
    connection.execute(
        f'''CREATE OR REPLACE FUNCTION "{canonical}"."{function}"() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF pg_trigger_depth() > 1 THEN
            IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
          END IF;
          IF TG_OP='DELETE' THEN
            IF TG_TABLE_SCHEMA = '{old}' THEN
              EXECUTE 'DELETE FROM "{canonical}"."{table.name}" WHERE "{table.key}" = $1' USING OLD."{table.key}";
            ELSE
              EXECUTE 'DELETE FROM "{old}"."{table.name}" WHERE "{table.key}" = $1' USING OLD."{table.key}";
            END IF;
            RETURN OLD;
          END IF;
          IF TG_TABLE_SCHEMA = '{old}' THEN
            EXECUTE '{canonical_upsert}' USING NEW;
          ELSE
            EXECUTE '{old_upsert}' USING NEW;
          END IF;
          RETURN NEW;
        END $$'''
    )
    for source in (old, canonical):
        connection.execute(
            f'DROP TRIGGER IF EXISTS "{lock_function}_statement" ON "{source}"."{table.name}"'
        )
        connection.execute(
            f'CREATE TRIGGER "{lock_function}_statement" BEFORE INSERT OR UPDATE OR DELETE '
            f'ON "{source}"."{table.name}" FOR EACH STATEMENT '
            f'EXECUTE FUNCTION "{canonical}"."{lock_function}"()'
        )
        connection.execute(
            f'DROP TRIGGER IF EXISTS "{function}_row" ON "{source}"."{table.name}"'
        )
        connection.execute(
            f'CREATE TRIGGER "{function}_row" AFTER INSERT OR UPDATE OR DELETE '
            f'ON "{source}"."{table.name}" FOR EACH ROW '
            f'EXECUTE FUNCTION "{canonical}"."{function}"()'
        )


def _copy(connection, source: str, destination: str, table: _Table, *, update: bool, prefer_newer: bool = False) -> int:
    columns, values = _transfer_columns(connection, source, destination, table.name)
    names = ",".join(f'"{name}"' for name in columns)
    updates = ",".join(f'"{name}"=EXCLUDED."{name}"' for name in columns if name != table.key)
    conflict = f'ON CONFLICT ("{table.key}") DO NOTHING'
    if update:
        conflict = f'ON CONFLICT ("{table.key}") DO UPDATE SET {updates} WHERE current IS DISTINCT FROM EXCLUDED'
        if prefer_newer:
            conflict += f' AND EXCLUDED."{table.version}" >= current."{table.version}"'
    cursor = connection.execute(
        f'INSERT INTO "{destination}"."{table.name}" AS current ({names}) '
        f'SELECT {values} FROM "{source}"."{table.name}" {conflict}'
    )
    return int(cursor.rowcount or 0)


def _table_mirror_installed(connection, schema: str, table: _Table) -> bool:
    names = (f"f5_lock_{table.name}_statement", f"f5_sync_{table.name}_row")
    count = connection.execute(
        "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE NOT t.tgisinternal AND n.nspname=%s AND c.relname=%s AND t.tgname = ANY(%s)",
        (schema, table.name, list(names)),
    ).fetchone()[0]
    return int(count) == 2


def _package_mirror_installed(old_db, canonical_db, old: str, canonical: str,
                              tables: tuple[_Table, ...]) -> bool:
    with old_db.connect() as old_connection, canonical_db.connect() as canonical_connection:
        return all(
            _table_mirror_installed(old_connection, old, table)
            and _table_mirror_installed(canonical_connection, canonical, table)
            for table in tables
        )


def _rollback_guard_present(connection, schema, table):
    return connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid=%s::regclass "
        "AND tgname='f5_legacy_authority' AND NOT tgisinternal)",
        (f'"{schema}"."{table.name}"',),
    ).fetchone()[0]


def _protect_legacy_authority(connection, canonical, table):
    connection.execute(f'''CREATE OR REPLACE FUNCTION "{canonical}".f5_reject_inactive_write()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Harness storage rolled back; use the legacy owner';
        END $$''')
    connection.execute(f'''CREATE TRIGGER f5_legacy_authority
        BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON "{canonical}"."{table.name}"
        FOR EACH STATEMENT EXECUTE FUNCTION "{canonical}".f5_reject_inactive_write()''')


def _locked_package(name: str, tables: tuple[_Table, ...], *, rollback: bool = False,
                    allow_reactivation: bool = True) -> dict[str, object]:
    old_name = "harness_auto_policy" if name == "auto-policy" else "harness_effectiveness"
    old, canonical, backup = _schema(old_name), _schema(_CANONICAL), _schema(_BACKUP)
    old_db, canonical_db = portal_database(schema=old_name), portal_database(schema=_CANONICAL)
    receipt: dict[str, object] = {"package": name, "tables": {}}
    if not rollback and _package_mirror_installed(old_db, canonical_db, old, canonical, tables):
        receipt["already_installed"] = True
        receipt["tables"] = {table.name: {"mirror": True, "changed": False} for table in tables}
        return receipt
    with atomic_transaction(old_db, canonical_db):
        control = old_db._current_connection()
        assert control is not None
        control.execute("SET LOCAL lock_timeout = '2s'")
        control.execute("SET LOCAL statement_timeout = '30s'")
        # Locks are acquired in the same order by every compatible binary and
        # by both operation directions, before any backfill or trigger change.
        locks = sorted((old, canonical))
        for schema in locks:
            for table in sorted(tables, key=lambda item: item.name):
                database = old_db if schema == old else canonical_db
                connection = database._current_connection()
                assert connection is not None
                connection.execute(
                    f'LOCK TABLE "{schema}"."{table.name}" IN ACCESS EXCLUSIVE MODE'
                )
        old_connection = old_db._current_connection()
        canonical_connection = canonical_db._current_connection()
        assert old_connection is not None and canonical_connection is not None
        if not rollback and all(
            _table_mirror_installed(old_connection, old, table)
            and _table_mirror_installed(canonical_connection, canonical, table)
            for table in tables
        ):
            receipt["already_installed"] = True
            receipt["tables"] = {table.name: {"mirror": True, "changed": False} for table in tables}
            return receipt
        guards = [_rollback_guard_present(canonical_connection, canonical, table) for table in tables]
        if any(guards) and not all(guards):
            raise RuntimeError(f"Incomplete rollback for {name}; inspect the package before switching")
        legacy_authoritative = all(guards)
        if legacy_authoritative:
            if rollback:
                receipt["already_rolled_back"] = True
                receipt["tables"] = {table.name: {"mirror": False, "changed": False} for table in tables}
                return receipt
            if not allow_reactivation:
                raise RuntimeError(f"Harness package {name} was rolled back; explicit apply required")
        for table in tables:
            _ensure_legacy_columns(old_connection, old, canonical, table.name)
            if rollback:
                _copy(old_connection, old, canonical, table, update=True, prefer_newer=True)
                copied = _copy(canonical_connection, canonical, old, table, update=True, prefer_newer=True)
                old_connection.execute(f'DROP TRIGGER IF EXISTS "f5_lock_{table.name}_statement" ON "{old}"."{table.name}"')
                old_connection.execute(f'DROP TRIGGER IF EXISTS "f5_sync_{table.name}_row" ON "{old}"."{table.name}"')
                canonical_connection.execute(f'DROP TRIGGER IF EXISTS "f5_lock_{table.name}_statement" ON "{canonical}"."{table.name}"')
                canonical_connection.execute(f'DROP TRIGGER IF EXISTS "f5_sync_{table.name}_row" ON "{canonical}"."{table.name}"')
                canonical_connection.execute(f'DROP FUNCTION IF EXISTS "{canonical}"."f5_sync_{table.name}"()')
                canonical_connection.execute(f'DROP FUNCTION IF EXISTS "{canonical}"."f5_lock_{table.name}"()')
                _protect_legacy_authority(canonical_connection, canonical, table)
                receipt["tables"][table.name] = {"copied_canonical_to_legacy": copied, "mirror": False}
                continue
            # Immutable first-deployment image, retained for forensic recovery.
            backup_table = f"legacy_{table.name}"
            old_columns = [row[0] for row in _columns(old_connection, old, table.name)]
            old_names = ",".join(f'"{column}"' for column in old_columns)
            snapshot_exists = old_connection.execute(
                "SELECT to_regclass(%s)", (f'"{backup}"."{backup_table}"',)
            ).fetchone()[0]
            if not snapshot_exists:
                old_connection.execute(
                    f'CREATE TABLE "{backup}"."{backup_table}" '
                    f'(LIKE "{old}"."{table.name}" INCLUDING ALL)'
                )
                _omit_snapshot_query_indexes(old_connection, backup, backup_table)
                old_connection.execute(
                    f'INSERT INTO "{backup}"."{backup_table}" ({old_names}) '
                    f'SELECT {old_names} FROM "{old}"."{table.name}"'
                )
            if legacy_authoritative:
                canonical_connection.execute(
                    f'DROP TRIGGER f5_legacy_authority ON "{canonical}"."{table.name}"'
                )
                # Both relations are locked. Only the legacy relation accepted writes
                # after rollback, including deletes and changes with older timestamps.
                canonical_connection.execute(
                    f'DELETE FROM "{canonical}"."{table.name}" dst WHERE NOT EXISTS '
                    f'(SELECT 1 FROM "{old}"."{table.name}" src WHERE src."{table.key}"=dst."{table.key}")'
                )
                copied = _copy(canonical_connection, old, canonical, table, update=True)
            else:
                copied = _copy(canonical_connection, old, canonical, table, update=True, prefer_newer=True)
                _copy(old_connection, canonical, old, table, update=True, prefer_newer=True)
            _create_mirror(canonical_connection, old, canonical, table,
                           f"portal:f5:{name}:{table.name}:{old}:{canonical}")
            counts = {}
            for schema, connection in ((old, old_connection), (canonical, canonical_connection)):
                counts[schema] = int(connection.execute(
                    f'SELECT count(*) FROM "{schema}"."{table.name}"'
                ).fetchone()[0])
            receipt["tables"][table.name] = {
                "backed_up_rows": int(old_connection.execute(
                    f'SELECT count(*) FROM "{backup}"."{backup_table}"'
                ).fetchone()[0]), "backfilled_rows": copied,
                "rows_after": counts, "mirror": True,
            }
    return receipt


def _selected_packages(package: str):
    if package == "all":
        return _PACKAGES
    selected = tuple(item for item in _PACKAGES if item[0] == package)
    if not selected:
        raise ValueError("package must be auto-policy, effectiveness, or all")
    return selected


def apply(package: str = "all", *, allow_reactivation: bool = True) -> dict[str, object]:
    """Install both mirrors; idempotent and independently reported by package."""
    selected = _selected_packages(package)
    HarnessEvolutionStore().install()
    with portal_database(schema=_CANONICAL).install_schema() as connection:
        if package in ("auto-policy", "all"):
            HarnessAutoPolicyStateStore.install_tables(connection)
        if package in ("effectiveness", "all"):
            HarnessEffectivenessStore.install_tables(connection)
    old_names = {
        "auto-policy": "harness_auto_policy",
        "effectiveness": "harness_effectiveness",
    }
    for package_name, _tables in selected:
        legacy = old_names[package_name]
        with portal_database(schema=legacy).install_schema() as connection:
            if legacy == "harness_auto_policy":
                HarnessAutoPolicyStateStore.install_tables(connection)
            else:
                HarnessEffectivenessStore.install_tables(connection, legacy_mirror=True)
    with portal_database(schema=_BACKUP).install_schema():
        pass
    return {"mode": "apply", "packages": [
        _locked_package(name, tables, allow_reactivation=allow_reactivation) for name, tables in selected
    ]}


def rollback(package: str = "all") -> dict[str, object]:
    """Return writes to legacy tables without restoring stale backup contents."""
    return {"mode": "rollback", "packages": [
        _locked_package(name, tables, rollback=True) for name, tables in _selected_packages(package)
    ]}


def status(package: str = "all") -> dict[str, object]:
    """Read-only row-count and mirror-trigger receipt for rollout checks."""
    result: dict[str, object] = {"mode": "status", "packages": []}
    for name, tables in _selected_packages(package):
        old_name = "harness_auto_policy" if name == "auto-policy" else "harness_effectiveness"
        old, canonical = _schema(old_name), _schema(_CANONICAL)
        old_db, new_db = portal_database(schema=old_name), portal_database(schema=_CANONICAL)
        package: dict[str, object] = {"package": name, "tables": {}}
        for table in tables:
            counts = {}
            for schema, database in ((old, old_db), (canonical, new_db)):
                try:
                    with database.connect() as connection:
                        counts[schema] = int(connection.execute(
                            f'SELECT count(*) FROM "{schema}"."{table.name}"'
                        ).fetchone()[0])
                except Exception as exc:
                    counts[schema] = f"unavailable:{type(exc).__name__}"
            legacy_authoritative = None
            try:
                with new_db.connect() as connection:
                    legacy_authoritative = _rollback_guard_present(connection, canonical, table)
                    mirrored = int(connection.execute(
                        "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
                        "JOIN pg_namespace n ON n.oid=c.relnamespace "
                        "WHERE NOT t.tgisinternal AND n.nspname=%s AND c.relname=%s "
                        "AND t.tgname=%s",
                        (canonical, table.name, f"f5_sync_{table.name}_row"),
                    ).fetchone()[0]) == 1
            except Exception:
                mirrored = False
            package["tables"][table.name] = {"row_counts": counts, "mirror_installed": mirrored,
                                           "legacy_authoritative": legacy_authoritative}
        result["packages"].append(package)
    return result


if __name__ == "__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("apply", "rollback", "status"))
    parser.add_argument("--package", choices=("auto-policy", "effectiveness", "all"), default="all")
    args = parser.parse_args()
    print(json.dumps(globals()[args.operation](args.package), sort_keys=True, default=str))
