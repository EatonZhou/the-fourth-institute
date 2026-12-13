"""Install iLink accounts, reminders, channel columns and route wakeups."""
NOTIFICATION_DDL = """
CREATE TABLE IF NOT EXISTS notification_preferences (
 portal_actor TEXT NOT NULL, category TEXT NOT NULL,
 enabled BOOLEAN NOT NULL DEFAULT FALSE, enabled_at TIMESTAMPTZ,
 baseline_ready BOOLEAN NOT NULL DEFAULT FALSE,
 mode TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(portal_actor,category)
);
CREATE TABLE IF NOT EXISTS notification_deliveries (
 key TEXT PRIMARY KEY, portal_actor TEXT NOT NULL, category TEXT NOT NULL,
 source_resident_id TEXT NOT NULL DEFAULT '', source_message_id TEXT NOT NULL,
 chatroom_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
 discovered_at DOUBLE PRECISION NOT NULL, sent_at TIMESTAMPTZ,
 invalid_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS notification_pending ON notification_deliveries(portal_actor,status,discovered_at);
"""


DDL = """
CREATE TABLE IF NOT EXISTS weixin_accounts (
 portal_actor TEXT PRIMARY KEY, ilink_bot_id TEXT UNIQUE NOT NULL,
 ilink_user_id TEXT NOT NULL, baseurl TEXT NOT NULL, bot_token TEXT NOT NULL,
 get_updates_buf TEXT NOT NULL DEFAULT '', context_token TEXT NOT NULL DEFAULT '',
 context_at TIMESTAMPTZ, typing_ticket TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'active', last_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS weixin_bindings (
 portal_actor TEXT PRIMARY KEY, session_id TEXT NOT NULL, data JSONB NOT NULL,
 expires_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP + INTERVAL '10 minutes'
);
CREATE TABLE IF NOT EXISTS platform_message_ids (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 channel TEXT NOT NULL, chat_id TEXT NOT NULL, external_id TEXT NOT NULL,
 quote_chat TEXT, at_ms BIGINT, shown TEXT, carried TEXT, quote_created_at TIMESTAMPTZ,
 UNIQUE(channel, chat_id, external_id)
);
CREATE INDEX IF NOT EXISTS quote_time ON platform_message_ids(quote_chat, at_ms) WHERE at_ms IS NOT NULL;
CREATE INDEX IF NOT EXISTS quote_expiry ON platform_message_ids(quote_created_at) WHERE quote_created_at IS NOT NULL;
"""


def install_route_notifications(conn, schema):
    from psycopg import sql
    # No credentials or user content leave the owning transaction.
    name = sql.Identifier(schema, "wake_telepus")
    conn.execute(sql.SQL("""CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_notify('tfi_changes',TG_TABLE_SCHEMA || ':telepus:' || TG_ARGV[0]); RETURN NULL; END $$""").format(name))
    for table, domain, operations, condition in (
        ("weixin_accounts","accounts","INSERT OR DELETE",""),
        ("weixin_accounts","accounts","UPDATE","WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.ilink_bot_id IS DISTINCT FROM NEW.ilink_bot_id)"),
        ("notification_preferences","preferences","INSERT OR UPDATE OR DELETE",""),
        ("chat_state","routes","INSERT",""),
        ("chat_state","routes","UPDATE","WHEN ((OLD.watch_resident_id,OLD.portal_actor) IS DISTINCT FROM (NEW.watch_resident_id,NEW.portal_actor))"),
        ("inputs","routes","INSERT",""),
    ):
        target = sql.Identifier(schema, table)
        trigger = sql.Identifier("wake_" + domain + ("_update" if operations == "UPDATE" else ""))
        conn.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(trigger, target))
        conn.execute(sql.SQL("CREATE TRIGGER {} AFTER {} ON {} FOR EACH ROW {} EXECUTE FUNCTION {}({})")
                     .format(trigger, sql.SQL(operations), target, sql.SQL(condition), name, sql.Literal(domain)))


def init_tables(connection):
    """Additive schema shared by new installs and the coordinated upgrade."""
    connection.executescript(DDL)
    for table in ('chat_state', 'inputs', 'message_links',
                  'question_sessions', 'attachment_deliveries'):
        connection.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS channel TEXT GENERATED ALWAYS AS "
                           "(CASE WHEN left(chat_id,7)='weixin:' THEN 'weixin' ELSE 'telegram' END) STORED")
    connection.execute("ALTER TABLE processed_updates ADD COLUMN IF NOT EXISTS channel TEXT NOT NULL DEFAULT 'telegram'")
    connection.execute('ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS send_count INTEGER NOT NULL DEFAULT 0')
    connection.execute('ALTER TABLE chat_state ADD COLUMN IF NOT EXISTS send_blocked BOOLEAN NOT NULL DEFAULT FALSE')
