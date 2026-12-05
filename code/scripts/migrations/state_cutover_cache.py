"""Replace Lineage snapshot triggers after Society, resource and execution cutover."""
from psycopg import sql

from management_common.portal.database import _database_schema
from management_common.state.registry import install_notifications, physical_name, trigger_names, Notification
from management_portal.society_service.lineage import snapshot_cache
from management_portal.society_service.watch_state import SOCIETY_STATE
from management_portal.resources.state_declaration import STATE as RESOURCE_STATE
from management_portal.execution.state import AGENT_CACHE

ENTRIES = SOCIETY_STATE, RESOURCE_STATE, AGENT_CACHE


def _legacy(conn, schema):
    # Include orphan functions for retired source tables. Restrict by the
    # former name, signature, schema and this generator's literal write target.
    return conn.execute("""
        SELECT p.proname, array(SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                                WHERE t.tgfoid=p.oid AND t.tgname=p.proname AND NOT t.tgisinternal) AS tables
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname=%s AND p.proname ~ '^snapshot_.*_(insert|update|delete)$'
          AND p.prorettype='trigger'::regtype AND p.pronargs=0 AND p.prosrc LIKE '%%lineage_snapshot_versions%%'
        ORDER BY p.proname
    """, (schema,)).fetchall()


def migrate(conn):
    schema = _database_schema("society")
    for row in _legacy(conn, schema):
        name, tables = (row["proname"], row["tables"]) if isinstance(row, dict) else row
        for table in tables:
            conn.execute(sql.SQL("DROP TRIGGER {} ON {}").format(sql.Identifier(name), sql.Identifier(schema, table)))
        conn.execute(sql.SQL("DROP FUNCTION {}()").format(sql.Identifier(schema, name)))
    # Replace the former independent WatchLineage triggers.
    for domain in ("lineage", "home_scheduled"):
        rule = Notification("society.lineages", domain, "lineage_id")
        for name in trigger_names(rule):
            conn.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(
                sql.Identifier(name), sql.Identifier(schema, "lineages")))
        conn.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(sql.Identifier(schema, trigger_names(rule)[0] + "_fn")))
    from management_portal.resources.lifecycle_record_store import install_project_notifications
    install_project_notifications(conn, _database_schema("resource_registry"))
    snapshot_cache.install(conn, schema)
    install_notifications(conn, ENTRIES)


def verify(conn):
    schema = _database_schema("society")
    if _legacy(conn, schema):
        raise ValueError("Legacy snapshot trigger functions remain")
    for entry in ENTRIES:
        for rule in entry.notifications:
            for name in trigger_names(rule):
                row = conn.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s)
                    AND tgname=%s AND tgenabled IN ('A','O')""", (physical_name(rule.table), name)).fetchone()
                if not row:
                    raise ValueError(f"Missing {rule.table}.{name}")
