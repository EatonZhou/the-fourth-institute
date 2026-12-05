"""Offline native reading state. The coordinator owns the transaction and stops writers."""
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.state import reads


def migrate_reads(conn):
    ui = _database_schema("portal_ui")
    with conn.cursor(row_factory=dict_row) as cur:
        original = cur.execute("SHOW search_path").fetchone()["search_path"]
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(ui)))
        cur.execute(sql.SQL("SET LOCAL search_path TO {},pg_catalog").format(sql.Identifier(ui)))
        existing = cur.execute("SELECT to_regclass('conversation_states') AS t").fetchone()["t"]
        legacy = existing and not cur.execute(
            """SELECT 1 FROM pg_attribute WHERE attrelid='conversation_states'::regclass
               AND attname='data' AND NOT attisdropped"""
        ).fetchone()
        if legacy:
            cur.execute("ALTER TABLE conversation_states ADD COLUMN data JSONB NOT NULL DEFAULT '{}'::jsonb")
            # Preserve colons within each notification ID. Stage key changes so an
            # old ID starting with 'site:' cannot collide halfway through the UPDATE.
            cur.execute("""CREATE TEMP TABLE native_read_remap ON COMMIT DROP AS
                SELECT actor,conversation_key,CASE
                    WHEN starts_with(conversation_key,'notification:') THEN
                        'notification:site:' || substr(conversation_key,length('notification:')+1)
                    ELSE 'notification:' || substr(conversation_key,length('lineage-notification:')+1)
                    END AS target
                FROM conversation_states WHERE starts_with(conversation_key,'notification:')
                    OR starts_with(conversation_key,'lineage-notification:')""")
            cur.execute("CREATE UNIQUE INDEX ON native_read_remap(actor,target)")
            if cur.execute("SELECT 1 FROM conversation_states WHERE starts_with(conversation_key,'__cutover__:') LIMIT 1").fetchone():
                raise ValueError("Reserved migration key already exists")
            cur.execute("""UPDATE conversation_states r SET conversation_key='__cutover__:' || m.target
                           FROM native_read_remap m WHERE (r.actor,r.conversation_key)=(m.actor,m.conversation_key)""")
            cur.execute("""UPDATE conversation_states r SET conversation_key=m.target FROM native_read_remap m
                           WHERE r.actor=m.actor AND r.conversation_key='__cutover__:' || m.target""")
        cur.execute(reads.DDL)
        cur.execute("DROP INDEX IF EXISTS conversation_states_unread_idx")
        remove_deleted_reader_rows(conn)
        cur.execute("SELECT set_config('search_path',%s,true)", (original,))


def remove_deleted_reader_rows(conn):
    states = sql.Identifier(_database_schema("portal_ui"), "conversation_states")
    deleted = sql.Identifier(_database_schema("resource_registry"), "deleted_identities")
    conn.execute(sql.SQL("""DELETE FROM {} r USING {} d WHERE d.kind='resident'
                 AND (r.actor=d.resource_id OR r.conversation_key='resident:' || d.resource_id)""").format(states,deleted))

    # Before Society hard-deletes its legacy rows, their own recorded deletion is
    # authoritative even if the permanent identity backfill is still underway.
    society = _database_schema("society")
    if conn.execute("""SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass(%s)
                       AND attname='deleted_at' AND NOT attisdropped""",
                    (society + ".residents",)).fetchone():
        residents = sql.Identifier(society, "residents")
        conn.execute(sql.SQL("""DELETE FROM {} r USING {} d WHERE d.deleted_at IS NOT NULL
                     AND (r.actor=d.resident_id OR r.conversation_key='resident:' || d.resident_id)""").format(states,residents))


def migrate_preferences(conn):
    ui = _database_schema("portal_ui")
    with conn.cursor(row_factory=dict_row) as cur:
        if not cur.execute("SELECT to_regclass(%s) AS old", (ui + ".user_preferences",)).fetchone()["old"]:
            return
        cur.execute(f"""INSERT INTO {ui}.associations(actor,namespace,association_key,value_json,updated_at)
                        SELECT actor,'portal.preferences','current',preferences_json,transaction_timestamp() FROM {ui}.user_preferences
                        ON CONFLICT DO NOTHING""")
        if cur.execute(f"""SELECT 1 FROM {ui}.user_preferences p LEFT JOIN {ui}.associations a
                       ON a.actor=p.actor AND a.namespace='portal.preferences' AND a.association_key='current'
                       WHERE p.preferences_json IS DISTINCT FROM a.value_json LIMIT 1""").fetchone():
            raise ValueError("Existing UI association conflicts with preferences")
        cur.execute(f"DROP TABLE {ui}.user_preferences")


def verify_reads(conn):
    table = sql.Identifier(_database_schema("portal_ui"), "conversation_states")
    with conn.cursor() as cur:
        cur.execute(sql.SQL("""SELECT 1 FROM {} WHERE jsonb_typeof(data)<>'object'
                    OR starts_with(conversation_key,'lineage-notification:')
                    OR starts_with(conversation_key,'__cutover__:') LIMIT 1""").format(table))
        if cur.fetchone():
            raise ValueError("Native reading state was not fully converted")


def _installed_domains(conn):
    from importlib import import_module
    for schema, root, domain in (
        ("portal_notice", "posts", "notice"),
        ("portal_wall", "wall_projects", "wall"),
        ("workbenches", "apps", "workbench"),
    ):
        with conn.cursor(row_factory=dict_row) as cur:
            if cur.execute("SELECT to_regclass(%s) AS relation", (_database_schema(schema) + "." + root,)).fetchone()["relation"]:
                yield import_module(".state_cutover_native_" + domain, __package__)


def migrate(conn):
    migrate_reads(conn)
    migrate_preferences(conn)
    for domain in _installed_domains(conn):
        domain.migrate(conn)
    remove_deleted_reader_rows(conn)


def verify(conn):
    verify_reads(conn)
    with conn.cursor(row_factory=dict_row) as cur:
        if cur.execute("SELECT to_regclass(%s) AS old", (_database_schema("portal_ui") + ".user_preferences",)).fetchone()["old"]:
            raise ValueError("Retired preferences table remains")
    for domain in _installed_domains(conn):
        domain.verify(conn)
