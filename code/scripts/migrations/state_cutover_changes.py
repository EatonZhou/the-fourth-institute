"""One offline transaction, including the durable feed floor. No runtime legacy branch."""
from psycopg import sql
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_common.state import changes
from management_portal.features.telepus import outbound_tasks as outbound
from management_portal.features.chatroom.declaration import STATE as CHATROOM


CLOCKS = (("resource_release", "paper_catalog_clock"), ("permission", "paper_access_clock"),
          ("paper", "review_catalog_clock"), ("paper", "review_projection_clock"),
          ("portal_ui", "paper_bookmark_clocks"), ("chatrooms", "message_changes"))
STREAMS = ("paper-catalog", "paper-access", "review-catalog", "review-projection", "chatroom", "conversation", "mailbox")


def table(owner, name):
    return sql.Identifier(_database_schema(owner), name)


def scalar(conn, stmt, params=()):
    row = conn.execute(stmt, params).fetchone()
    return next(iter(row.values())) if isinstance(row,dict) else row[0]


def prepare(conn):
    """Run before ANY old clock is removed. RESTART is transactional, unlike setval."""
    changes.install(conn)
    if scalar(conn, sql.SQL("SELECT count(*) FROM {}").format(changes.qualified("changes"))):
        raise ValueError("Seed the feed before installing writers or migrating source rows")
    high = max(scalar(conn, sql.SQL("SELECT coalesce(max(revision),0) FROM {}").format(table(s,t))) for s,t in CLOCKS)
    high = max(high, scalar(conn, sql.SQL("SELECT last_value FROM {}").format(
        table("chatrooms", "message_changes_revision_seq")))) + 1
    conn.execute(sql.SQL("ALTER SEQUENCE {} RESTART WITH {}").format(changes.qualified("revision"),sql.Literal(high+1)))
    for stream in STREAMS:
        conn.execute(sql.SQL("INSERT INTO {}(stream,scope,key,revision,present) VALUES(%s,'','',%s,true)").format(
                     changes.qualified("changes")), (stream,high))


def _telepus(conn):
    owner = sql.Identifier(_database_schema("telepus"))
    def execute(stmt):
        return conn.execute(sql.SQL(stmt).format(t=owner))
    execute("""
        ALTER TABLE {t}.platform_message_ids ADD COLUMN quote_chat text, ADD COLUMN at_ms bigint, ADD COLUMN shown text,
            ADD COLUMN carried text, ADD COLUMN quote_created_at timestamptz;
        CREATE INDEX quote_time ON {t}.platform_message_ids(quote_chat,at_ms) WHERE at_ms IS NOT NULL;
        CREATE INDEX quote_expiry ON {t}.platform_message_ids(quote_created_at) WHERE quote_created_at IS NOT NULL;
        UPDATE {t}.platform_message_ids p SET quote_chat=w.chat_id,at_ms=w.at_ms, shown=w.shown, carried=w.carried,
                quote_created_at=w.created_at FROM {t}.weixin_messages w
                WHERE p.channel='weixin' AND p.id=w.local_id;
        ALTER TABLE {t}.attachment_deliveries ADD COLUMN is_callback boolean NOT NULL DEFAULT false;
        INSERT INTO {t}.attachment_deliveries(token,chat_id,attachment_json,created_at,updated_at,expires_at,
                telegram_user_id,portal_actor,is_callback)
                SELECT token,chat_id,payload_json,created_at,created_at,expires_at,'','',true FROM {t}.callback_tokens;
        ALTER TABLE {t}.question_sessions ADD COLUMN question_source jsonb NOT NULL DEFAULT '{{}}';
        UPDATE {t}.question_sessions q SET question_source=m.value::jsonb FROM {t}.meta m
                WHERE m.key='question-source:' || q.session_id;
        ALTER TABLE {t}.chat_state ADD COLUMN waiting_notice jsonb NOT NULL DEFAULT '{{}}';
        INSERT INTO {t}.chat_state(chat_id,created_at,updated_at,waiting_notice)
                SELECT substr(key,9),now(),now(),value::jsonb FROM {t}.meta WHERE left(key,8)='waiting:'
                ON CONFLICT(chat_id) DO UPDATE SET waiting_notice=excluded.waiting_notice;
        DELETE FROM {t}.meta WHERE left(key,8)='waiting:' OR left(key,16)='question-source:' OR key='schema_version';
        CREATE INDEX processed_update_expiry ON {t}.processed_updates(processed_at);
        DELETE FROM {t}.processed_updates WHERE processed_at < now()-interval '7 days'
        """)
    if scalar(conn, sql.SQL("""SELECT count(*) FROM {t}.weixin_messages w
            LEFT JOIN {t}.platform_message_ids p ON p.channel='weixin' AND p.id=w.local_id
            WHERE (w.chat_id,w.at_ms,w.shown,w.carried,w.created_at) IS DISTINCT FROM
                  (p.quote_chat,p.at_ms,p.shown,p.carried,p.quote_created_at)""").format(t=owner)):
        raise ValueError("Weixin quote has no matching platform message identity")
    for row in execute("SELECT chat_id,message_id,created_at FROM {t}.delivered_messages"):
        chat, message, created_at = (row.values() if isinstance(row,dict) else row)
        kind = outbound.WEIXIN if chat.startswith("weixin:") else outbound.TELEGRAM
        item = dict(delivery=message,generation=0)
        # Preserve the existing deduplication decision. The old row only proved a
        # claim, so its terminal task carries no invented transport acknowledgement.
        conn.execute(sql.SQL("""INSERT INTO {}(kind,task_id,owner_service,order_key,state,created_at,updated_at,
                    ended_at,deadline_at,payload,result_ref,last_error)
                    VALUES(%s,%s,'Web',%s,'cancelled',%s,%s,%s,%s,%s,%s,'Pre-cutover delivery claim')""")
                     .format(table("business_tasks","tasks")), (kind,outbound.delivery_id(chat,item,0),chat,
                     created_at,created_at,created_at,created_at,Jsonb({"chat_id":chat,"item":item}),
                     Jsonb({"previously_claimed":True})))
    execute("DROP TABLE {t}.weixin_messages, {t}.callback_tokens, {t}.audit_events, {t}.delivered_messages")


def migrate_sources(conn):
    """After prepare, when sources and target tables exist. Caller owns the transaction."""
    society = sql.Identifier(_database_schema("society"))
    rooms = sql.Identifier(_database_schema("chatrooms"))
    conn.execute(sql.SQL("""
        DROP TRIGGER conversation_event_delivery_insert ON {s}.conversation_events;
        DROP FUNCTION {s}.lineage_enqueue_conversation_event();
        DROP TABLE {s}.conversation_event_delivery;
        ALTER TABLE {r}.rooms ADD COLUMN called_residents text[] NOT NULL DEFAULT '{{}}';
        UPDATE {r}.rooms room SET called_residents=x.ids FROM
           (SELECT chatroom_id,array_agg(resident_id ORDER BY resident_id) ids
            FROM {r}.called_residents GROUP BY chatroom_id) x WHERE room.chatroom_id=x.chatroom_id;
        DROP TABLE {r}.called_residents, {r}.message_changes
        """).format(s=society,r=rooms))
    _telepus(conn)
    from management_portal.features.telepus.weixin_store import install_route_notifications
    install_route_notifications(conn, _database_schema("telepus"))
    for owner in ("society","agent","portal_ui","chatrooms"):
        changes.install_sources(conn, CHATROOM if owner == "chatrooms" else changes.STATE, owner)


def migrate(conn):
    prepare(conn)
    migrate_sources(conn)


def verify(conn):
    for owner, names in (("telepus",("weixin_messages","callback_tokens","audit_events","delivered_messages")),
                         ("society",("conversation_event_delivery",)),("chatrooms",("called_residents","message_changes"))):
        for name in names:
            if scalar(conn, "SELECT to_regclass(%s)",(_database_schema(owner)+"."+name,)) is not None:
                raise RuntimeError(f"Still installed: {owner}.{name}")
    for stream in STREAMS:
        if changes.page(conn,stream).floor <= 0:
            raise RuntimeError(f"Missing migrated stream floor: {stream}")
