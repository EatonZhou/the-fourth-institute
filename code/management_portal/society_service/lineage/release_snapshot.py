"""Lineage-owned definition reads on Distribution's current source snapshot."""
from __future__ import annotations

import hashlib

from psycopg import sql

from .. import blackboard_storage
from ..family import storage as family_storage
from ..graph import duty_storage, graph_storage
from ..resident import storage as resident_storage
from . import data_definitions, metadata_storage, state_domains


# Expose only the graph hydrator's inputs. In particular, Resident runtime
# state, account bindings, and Blackboard entries are outside this surface.
_GRAPH_COLUMNS = {
    **{name: columns for name, columns in graph_storage.COLUMNS.items() if name != "lineage_handoff_invocations"},
    **duty_storage.COLUMNS,
    "lineages": tuple(name for name in metadata_storage.COLUMNS["lineages"] if not name.startswith("runtime_")),
    "lineage_layout_positions": ("lineage_id", "object_id", "x", "y"),
    "residents": ("resident_id", "title", "backend", "created_at", "updated_at"),
    "families": family_storage.COLUMNS["families"],
    "family_residents": family_storage.COLUMNS["family_residents"],
}


# These physical columns are the portable INSERT contract. Keep the full
# definition rows, including Lineage revision metadata, outside graph hydration.
STRUCTURE_COLUMNS = {
    **{name: columns for name, columns in _GRAPH_COLUMNS.items() if name not in {
        "lineage_handoff_items",
    }},
    "lineages": metadata_storage.COLUMNS["lineages"],
    **{name: tuple(dict.fromkeys(("resident_id", *resident_storage.columns(resident_storage.DOMAIN_TABLES[name]))))
       for name in ("residents",)},
    "resident_workspace_bindings": ("resident_id", "workspace_id", "purpose"),
}


def _structure_view(table: str, columns: tuple[str, ...]) -> str:
    return table if _GRAPH_COLUMNS.get(table) == columns else "structure_" + table


def _view_schema(lineage_schema: str) -> str:
    name = lineage_schema + "_releasing"
    if len(name.encode()) <= 63:
        return name
    digest = hashlib.sha256(lineage_schema.encode()).hexdigest()[:16]
    return lineage_schema[:46] + "_" + digest


def install(connection, lineage_schema: str) -> None:
    """Install alongside the Lineage schema, without adding any privileges."""
    schema = _view_schema(lineage_schema)
    connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    connection.execute(sql.SQL("DROP VIEW IF EXISTS {}").format(
        sql.Identifier(schema, "structure_facade_members")))
    connection.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(
        sql.Identifier(lineage_schema, "facade_members")))
    views = {**_GRAPH_COLUMNS, **{
        _structure_view(table, columns): columns for table, columns in STRUCTURE_COLUMNS.items()
    }}
    sources = {_structure_view(table, columns): table for table, columns in STRUCTURE_COLUMNS.items()}
    for view, columns in views.items():
        projection = sql.SQL(", ").join(map(sql.Identifier, columns))
        if view == "families":
            old = connection.execute("""
                SELECT attname FROM pg_attribute
                WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped
                ORDER BY attnum""", (sql.Identifier(schema, view).as_string(),)).fetchall()
            names = [row["attname"] for row in old]
            retired = {"auto_migrate": sql.SQL("NULL::boolean AS auto_migrate"),
                       "auto_migrate_priority": sql.SQL("NULL::text[] AS auto_migrate_priority")}
            if retired.keys() & set(names):
                projection = sql.SQL(", ").join(retired[name] if name in retired else sql.Identifier(name)
                    for name in dict.fromkeys([*names, *columns]))
        select = sql.SQL("SELECT {} FROM {}").format(
            projection,
            sql.Identifier(lineage_schema, sources.get(view, view)),
        )
        _install_view(connection, schema, view, select)
    if connection.execute("""SELECT 1 FROM information_schema.columns
            WHERE table_schema=%s AND table_name='families'
            AND column_name IN ('auto_migrate','auto_migrate_priority') LIMIT 1""", (lineage_schema,)).fetchone():
        connection.execute(sql.SQL("ALTER TABLE {} DROP COLUMN IF EXISTS auto_migrate, "
                                   "DROP COLUMN IF EXISTS auto_migrate_priority").format(
            sql.Identifier(lineage_schema, "families")))
    _install_view(connection, schema, "resident_creation_operations", sql.SQL("""
        SELECT lineage_id, creation_key, jsonb_build_object('resident_id', operation_json->>'resident_id') AS operation_json
        FROM {} WHERE starts_with(creation_key, 'personal-phone-assistant:')
    """).format(sql.Identifier(lineage_schema, "resident_creation_operations")))


def _install_view(connection, schema, table, select):
    # WITH makes the view non-updatable. NOT MATERIALIZED lets PostgreSQL
    # push the selected Lineage or object keys down into the owner indexes.
    connection.execute(sql.SQL("""
        CREATE OR REPLACE VIEW {} WITH (security_invoker = true) AS
        WITH graph_source AS NOT MATERIALIZED ({}) SELECT * FROM graph_source
    """).format(sql.Identifier(schema, table), select))


def read_structure_rows(connection, lineage_schema: str, table: str, predicates: dict) -> list[dict]:
    """Read declared portable row shapes from the caller's source snapshot."""
    columns = STRUCTURE_COLUMNS[table]
    if not predicates or not all(predicates.values()):
        return []
    conditions = [sql.SQL("{} = ANY(%s)").format(sql.Identifier(key)) for key in predicates]
    query = sql.SQL("SELECT {} FROM {} WHERE {}").format(
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.Identifier(_view_schema(lineage_schema), _structure_view(table, columns)),
        sql.SQL(" AND ").join(conditions),
    )
    return connection.execute(query, [sorted(set(values)) for values in predicates.values()]).fetchall()


def read_definitions(connection, lineage_schema: str, lineage_ids) -> dict:
    """Hydrate the requested owner definitions in the caller's frozen snapshot."""
    ids = sorted(set(lineage_ids))
    if not ids:
        return {}
    if (connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] != "on"
            or connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] != "repeatable read"):
        raise RuntimeError("Lineage release reads require a repeatable-read, read-only source snapshot")
    previous = connection.execute("SHOW search_path").fetchone()["search_path"]
    # Limit the shared owner hydrator to the owner views. A failed hydration
    # rolls back the search path with the savepoint and leaves the snapshot usable.
    with connection.transaction():
        connection.execute(sql.SQL("SET LOCAL search_path TO pg_catalog, {}, pg_temp").format(
            sql.Identifier(_view_schema(lineage_schema))))
        definitions = {
            row["lineage_id"]: state_domains.definition_projection(row)
            for row in data_definitions._read_definitions(connection, ids)
        }
        for lineage_id in ids:
            if lineage_id not in definitions:
                raise KeyError(lineage_id)
        connection.execute("SELECT set_config('search_path', %s, true)", (previous,))
    return definitions
