"""Persistent iLink credentials, binding sessions and ordered outbound work."""
from __future__ import annotations
from management_common.tasks.schema import ACTIVE

from functools import cached_property
import hashlib
from uuid import uuid4

from . import outbound_tasks as outbound

from management_common.postgres.database import PostgresDatabase

from .postgres import database_url
from .router_store import document, now_iso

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


def chat_key(bot_id):
    # Telegram chat IDs are decimal; this namespaced key preserves all existing
    # primary keys and gives every channel/chat pair one unambiguous identity.
    return "weixin:" + bot_id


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


class WeixinStore:
    def __init__(self, router_store):
        self.router = router_store

    @cached_property
    def _locks(self):
        return PostgresDatabase(database_url(), schema=self.router.schema)

    def lock(self, actor, *, blocking=True):
        """Serialize per-user side effects across processes without an open transaction."""
        key = int.from_bytes(hashlib.sha256(("weixin:" + actor).encode()).digest()[:8], "big", signed=True)
        self.router.init_schema()
        return self._locks.advisory_lock(key, blocking=blocking)

    def finish_empty_poll(self, account, cursor):
        # Serialize this cursor-only update with rebinds and newer polls in SQL.
        with self.router.connect() as c:
            c.execute("UPDATE weixin_accounts SET get_updates_buf=?, last_error='' "
                      "WHERE portal_actor=? AND status='active' AND bot_token=? AND get_updates_buf=?",
                      (cursor, account['portal_actor'], account['bot_token'], account['get_updates_buf']))

    def account(self, actor):
        self.router.init_schema()
        with self.router.connect() as c:
            row = c.execute("SELECT * FROM weixin_accounts WHERE portal_actor=?", (actor,)).fetchone()
        return dict(row) if row else None

    def active_actors(self):
        """Only scheduling identities are cached; sending rechecks the current binding."""
        from management_common.state.notifications import generations
        self.router.init_schema()
        clock = generations(self.router._dsn)
        saved = getattr(self, "_active", None)
        if saved and clock.current(saved[0]):
            return saved[1]
        token = clock.snapshot(self.router.schema + ":telepus:accounts")
        with self.router.connect() as c:
            actors = tuple(r["portal_actor"] for r in c.execute(
                "SELECT portal_actor FROM weixin_accounts WHERE status='active'").fetchall())
        self._active = (token, actors)
        return actors

    def public_accounts(self):
        """The shared binding list never loads credentials or scanner identifiers."""
        self.router.init_schema()
        with self.router.connect() as c:
            return [dict(r) for r in c.execute(
                'SELECT portal_actor,status FROM weixin_accounts ORDER BY lower(portal_actor)').fetchall()]

    def save_account(self, actor, result):
        from .notifications import Notifications
        Notifications(self.router).clear(actor)
        with self.router.connect() as c:
            c.execute("INSERT INTO weixin_accounts(portal_actor,ilink_bot_id,ilink_user_id,baseurl,bot_token) "
                      "VALUES(?,?,?,?,?) ON CONFLICT(portal_actor) DO UPDATE SET "
                      "ilink_bot_id=excluded.ilink_bot_id,ilink_user_id=excluded.ilink_user_id,baseurl=excluded.baseurl,"
                      "bot_token=excluded.bot_token,status='active',get_updates_buf='',context_token='',typing_ticket='',last_error=''",
                      (actor, result['ilink_bot_id'], result['ilink_user_id'], result['baseurl'], result['bot_token']))

    def update(self, actor, **fields):
        allowed = {'get_updates_buf', 'context_token', 'context_at', 'typing_ticket', 'status', 'last_error'}
        if set(fields) - allowed:
            raise ValueError('invalid account fields')
        with self.router.connect() as c:
            c.execute('UPDATE weixin_accounts SET ' + ','.join(f'{k}=?' for k in fields) + ' WHERE portal_actor=?',
                      (*fields.values(), actor))

    def binding(self, actor, session_id):
        with self.router.connect() as c:
            c.execute('DELETE FROM weixin_bindings WHERE expires_at < CURRENT_TIMESTAMP')
            row = c.execute('SELECT data FROM weixin_bindings WHERE portal_actor=? AND session_id=?', (actor, session_id)).fetchone()
        return row['data'] if row else None

    def save_binding(self, actor, session_id, data):
        with self.router.connect() as c:
            c.execute('INSERT INTO weixin_bindings(portal_actor,session_id,data) VALUES(?,?,?) '
                      'ON CONFLICT(portal_actor) DO UPDATE SET session_id=excluded.session_id,data=excluded.data,expires_at=excluded.expires_at',
                      (actor, session_id, document(data)))

    def delete_binding(self, actor):
        with self.router.connect() as c:
            c.execute('DELETE FROM weixin_bindings WHERE portal_actor=?', (actor,))

    def local_id(self, chat, external_id):
        """Lossless indirection for arbitrary platform IDs, including uint64 IDs."""
        with self.router.connect() as c:
            row = c.execute("INSERT INTO platform_message_ids(channel,chat_id,external_id) VALUES('weixin',?,?) "
                            "ON CONFLICT(channel,chat_id,external_id) DO UPDATE SET external_id=excluded.external_id RETURNING id",
                            (chat, str(external_id))).fetchone()
        return int(row[0])

    def external_id(self, chat, local_id):
        with self.router.connect() as c:
            row = c.execute("SELECT external_id FROM platform_message_ids WHERE channel='weixin' AND chat_id=? AND id=?",
                            (chat, int(local_id))).fetchone()
        return row[0] if row else ''

    def enqueue(self, chat, item, *, task_id=None):
        item = outbound.transport_item(item)
        with self.router.transaction() as c:
            account = c.execute("SELECT portal_actor FROM weixin_accounts WHERE ilink_bot_id=?", (chat[7:],)).fetchone()
            if not account:
                raise ValueError("Weixin binding unavailable")
            if item.get('attachment_token') and not item.get('delivery'):
                # Under the per-actor lock a numbered retry joins a pending upload.
                # An explicit resend after success has its own fresh token.
                if c.execute(f"SELECT 1 FROM {outbound.table()} WHERE kind=? AND order_key=? AND actor=? "
                             f"AND state IN {ACTIVE} AND cancel_requested_at IS NULL "
                             "AND payload->'item'->>'attachment_token'=? AND NOT jsonb_exists(progress,'upload_error')",
                             (outbound.WEIXIN, chat, account[0], item['attachment_token'])).fetchone():
                    return
            if item.get('notification_actor'):
                # A notification task renders the current ledger at send time.
                # One outstanding task covers all events received before dispatch.
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", ('weixin-notice:' + chat,))
                if c.execute(f"SELECT 1 FROM {outbound.table()} WHERE kind=? AND actor=? AND state IN {ACTIVE} "
                             "AND cancel_requested_at IS NULL AND payload->'item'->>'notification_actor'=?",
                             (outbound.WEIXIN, account[0], account[0])).fetchone():
                    return
            if item.get('delivery') and not task_id:
                task_id = outbound.delivery_id(chat, item, 0)
                if c.execute(f"SELECT 1 FROM {outbound.table()} WHERE kind=? AND task_id=?",
                             (outbound.WEIXIN, task_id)).fetchone():
                    return
            task_id = task_id or uuid4().hex
            outbound.tasks.enqueue(c.raw, kind=outbound.WEIXIN, task_id=task_id,
                                   actor=account[0], subject=(item.get('link') or {}).get('resident_id', ''),
                                   payload={'chat_id': chat, 'item': item})
            if not item.get('notification_actor'):
                # A reminder requests a fresh rendering of the notification ledger.
                # A reply to the user takes precedence over that rendering (a
                # question card may itself satisfy the outstanding reminder).
                # Retire the obsolete request and accept a new one after the reply.
                reminders = c.execute(f"""SELECT task_id,state FROM {outbound.table()} WHERE kind=? AND order_key=?
                        AND state IN {ACTIVE} AND cancel_requested_at IS NULL
                        AND NOT jsonb_exists(progress,'sending_keys') AND jsonb_exists(payload->'item','notification_actor')
                        ORDER BY task_id FOR UPDATE""", (outbound.WEIXIN, chat)).fetchall()
                superseded = bool(reminders)
                for reminder in reminders:
                    outbound.tasks.record(c.raw, outbound.WEIXIN, reminder["task_id"],
                                          terminal="cancelled" if reminder["state"] == "queued" else None,
                                          cancelled_at=outbound.tasks.NOW, values={"next_attempt_at": outbound.tasks.NOW,
                                          "last_error": "Reminder superseded by a chat reply"})
                if superseded:
                    self.enqueue(chat, {'notification_actor': account[0]})
            return task_id

    def pending(self, chat, *, manual=False):
        with self.router.connect() as c:
            if manual:
                return c.execute(f"SELECT task_id AS id,payload->'item' AS item,result_ref FROM {outbound.table()} "
                                 "WHERE kind=? AND order_key=? AND state='succeeded' "
                                 "AND actor=(SELECT portal_actor FROM weixin_accounts WHERE ilink_bot_id=?) "
                                 "AND jsonb_exists(result_ref, 'next_part') AND NOT jsonb_exists(progress,'more_claimed') "
                                 "AND deadline_at>now() ORDER BY created_at,task_id LIMIT 1", (outbound.WEIXIN, chat, chat[7:])).fetchall()
            return c.execute(f"SELECT task_id AS id, payload->'item' AS item FROM {outbound.table()} "
                             f"WHERE kind=? AND order_key=? AND state IN {ACTIVE} "
                             "ORDER BY created_at,task_id", (outbound.WEIXIN, chat)).fetchall()

    def continue_next(self, chat):
        with self.router.transaction() as c:
            rows = self.pending(chat, manual=True)
            if not rows:
                return
            row = rows[0]
            updated = outbound.tasks.record(c.raw, outbound.WEIXIN, row["id"], match=outbound.tasks.Match(missing=("progress", "more_claimed")),
                                            merge={"progress": {"more_claimed": True}}, touch=False)
            if updated:
                ref = row['result_ref']
                self.enqueue(chat, {**row['item'], 'part': ref['next_part'],
                                    'send_id': ref['send_id']}, task_id=f"{ref['send_id']}.{ref['next_part']}")

    def wake(self, chat):
        with self.router.transaction() as c:
            outbound.tasks.record(c.raw, outbound.WEIXIN, match=outbound.tasks.Match(order_key=chat, states=("queued",), last_error="Waiting for a Weixin message"), values={"next_attempt_at": outbound.tasks.NOW}, touch=False)

    def processed(self, local_id):
        with self.router.connect() as c:
            c.execute("INSERT INTO processed_updates(update_id,processed_at,channel) VALUES(?,?,'weixin') "
                      "ON CONFLICT DO NOTHING", (-local_id, now_iso()))

    def budget(self, chat, *, reset=False, spent=False, blocked=False):
        with self.router.connect() as c:
            if reset:
                c.execute('UPDATE chat_state SET send_count=0,send_blocked=FALSE WHERE chat_id=?', (chat,))
            elif spent:
                c.execute('UPDATE chat_state SET send_count=send_count+1 WHERE chat_id=?', (chat,))
            elif blocked:
                c.execute('UPDATE chat_state SET send_blocked=TRUE WHERE chat_id=?', (chat,))
            row = c.execute('SELECT send_count,send_blocked FROM chat_state WHERE chat_id=?', (chat,)).fetchone()
        return (int(row[0]), bool(row[1])) if row else (0, False)
