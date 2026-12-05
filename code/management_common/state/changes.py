"""Durable, commit-ordered high watermarks. Source owners install deferred row triggers."""
from __future__ import annotations

from dataclasses import dataclass
from psycopg import sql

from management_common.portal.database import _database_schema
from management_common.state.registry import StateDeclaration, Stream, Table


STATE = StateDeclaration(
    owner="portal_changes",
    tables=(Table("portal_changes.changes", "runtime", "clear"),),
    streams=(
        Stream("conversation", ("society.conversation_events","society.residents"), "Society schema", "resident_id"),
        Stream("mailbox", ("society.user_pending_requests", "society.lineage_human_notifications",
                           "society.resident_mailbox", "agent.chat_actor_activity",
                           "portal_ui.conversation_states"), "reader", "conversation_key"),
    ),
)


def schema():
    return _database_schema("portal_changes")


def qualified(name):
    return sql.Identifier(schema(), name)


def install(connection):
    # Multiple source owners may bootstrap concurrently on a fresh instance.
    # Serialize first installation without taking DDL locks on each service start.
    signature = schema() + ".record(text,text,text,boolean)"
    def installed():
        row = connection.execute("SELECT to_regprocedure(%s) IS NOT NULL AS installed", (signature,)).fetchone()
        return row["installed"] if isinstance(row, dict) else row[0]
    if installed():
        return
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (schema() + ":install",))
    if installed():
        return
    namespace = sql.Identifier(schema())
    connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(namespace))
    connection.execute(sql.SQL("""
        CREATE SEQUENCE IF NOT EXISTS {s}.revision;
        CREATE TABLE IF NOT EXISTS {s}.changes (
            stream text NOT NULL, scope text NOT NULL, key text NOT NULL,
            revision bigint NOT NULL, present boolean NOT NULL,
            changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (stream, scope, key),
            CHECK (key <> '' OR (scope = '' AND present))
        ) WITH (autovacuum_vacuum_scale_factor=0.02, autovacuum_analyze_scale_factor=0.02);
        CREATE INDEX IF NOT EXISTS changes_since ON {s}.changes(stream,scope,revision);
        CREATE INDEX IF NOT EXISTS changes_expiry ON {s}.changes(changed_at) WHERE NOT present;
        CREATE OR REPLACE FUNCTION {s}.record(s text, bucket text, item text, exists_now boolean)
        RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE tick bigint;
        BEGIN
            IF item = '' THEN RAISE EXCEPTION 'Empty change key'; END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('{schema_name}:commit', 0));
            tick := nextval('{schema_name}.revision');
            INSERT INTO {s}.changes VALUES(s,bucket,item,tick,exists_now,clock_timestamp())
            ON CONFLICT (stream,scope,key) DO UPDATE SET revision=excluded.revision,
                present=excluded.present, changed_at=excluded.changed_at;
            PERFORM pg_notify('tfi_changes','{schema_name}:stream:' || s);
        END $$;
        CREATE OR REPLACE FUNCTION {s}.track() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE data jsonb; bucket text; previous jsonb; old_bucket text;
        BEGIN
            IF TG_OP='DELETE' THEN data:=to_jsonb(OLD); ELSE data:=to_jsonb(NEW); END IF;
            bucket := CASE WHEN TG_ARGV[1]='' THEN TG_ARGV[6] ELSE data->>TG_ARGV[1] END;
            IF TG_ARGV[5]='lower' THEN bucket:=lower(bucket); END IF;
            IF TG_OP='UPDATE' THEN
                previous := to_jsonb(OLD);
                old_bucket := CASE WHEN TG_ARGV[1]='' THEN TG_ARGV[6] ELSE previous->>TG_ARGV[1] END;
                IF TG_ARGV[5]='lower' THEN old_bucket:=lower(old_bucket); END IF;
                IF (old_bucket, previous->>TG_ARGV[2]) IS DISTINCT FROM (bucket, data->>TG_ARGV[2]) THEN
                    PERFORM {s}.record(TG_ARGV[0],old_bucket,TG_ARGV[3] || (previous->>TG_ARGV[2]),TG_ARGV[4]='keep');
                END IF;
            END IF;
            PERFORM {s}.record(TG_ARGV[0],bucket,TG_ARGV[3] || (data->>TG_ARGV[2]),
                               TG_OP <> 'DELETE' OR TG_ARGV[4]='keep');
            RETURN NULL;
        END $$;
        """).format(s=namespace, schema_name=sql.SQL(schema())))


def track(connection, table_schema, table, *, stream, key, scope="", prefix="",
          events=("INSERT", "UPDATE", "DELETE"), delete_keeps_object=False, lower_scope=False, fixed_scope=""):
    if not events or set(events) - {"INSERT", "UPDATE", "DELETE"}:
        raise ValueError("Invalid trigger events")
    target = sql.Identifier(table_schema, table)
    name = sql.Identifier("changes_" + stream.replace("-", "_"))
    args = (stream, scope, key, prefix, "keep" if delete_keeps_object else "", "lower" if lower_scope else "", fixed_scope)
    connection.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(name, target))
    connection.execute(sql.SQL("""
        CREATE CONSTRAINT TRIGGER {} AFTER {} ON {} DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION {}({})
        """).format(name, sql.SQL(" OR ").join(map(sql.SQL, events)), target,
                    qualified("track"), sql.SQL(",").join(map(sql.Literal, args))))


@dataclass(frozen=True)
class Page:
    floor: int
    head: int
    cursor: int
    reset: bool
    items: list


def page(connection, stream, scope="", *, after=None, limit=200, include_broadcast=False):
    """Read floor, head and ordered page from one statement snapshot."""
    if limit <= 0:
        raise ValueError("Change page limit must be positive")
    scopes = [scope, ""] if include_broadcast and scope else [scope]
    rows = connection.execute(sql.SQL("""
        WITH floor AS (SELECT coalesce((SELECT revision FROM {t}
                    WHERE stream=%s AND scope='' AND key=''),0) AS floor),
        bounds AS (SELECT floor, greatest(floor,coalesce((SELECT max(revision) FROM {t}
                    WHERE stream=%s AND scope=ANY(%s)),0)) AS head FROM floor)
        SELECT floor,head,p.key,p.present,p.revision FROM bounds
        LEFT JOIN LATERAL (SELECT key,present,revision FROM {t}
                    WHERE stream=%s AND scope=ANY(%s) AND key<>'' AND revision>%s
                        AND %s BETWEEN floor AND head
                    ORDER BY revision LIMIT %s) p ON true ORDER BY p.revision
        """).format(t=qualified("changes")), (stream, stream, scopes, stream, scopes, after, after, limit)).fetchall()
    def value(row, n, name):
        return row[name] if isinstance(row, dict) else row[n]
    floor, head = value(rows[0], 0, "floor"), value(rows[0], 1, "head")
    items = [(value(r, 2, "key"), value(r, 3, "present"), value(r, 4, "revision"))
             for r in rows if value(r, 2, "key") is not None]
    return Page(floor, head, items[-1][2] if items else head,
                after is None or not floor <= after <= head, items)


def prune(connection, *, limit=1000):
    """Discard expired removals and advance affected stream floors atomically."""
    return connection.execute(sql.SQL("""
        WITH dead AS (SELECT stream,scope,key FROM {t} WHERE NOT present
                AND changed_at < now() - interval '7 days' ORDER BY changed_at
                LIMIT %s FOR UPDATE SKIP LOCKED),
        removed AS (DELETE FROM {t} USING dead WHERE
                ({t}.stream,{t}.scope,{t}.key)=(dead.stream,dead.scope,dead.key)
                RETURNING {t}.stream,{t}.revision)
        INSERT INTO {t}(stream,scope,key,revision,present)
        SELECT stream,'','',max(revision),true FROM removed GROUP BY stream
        ON CONFLICT(stream,scope,key) DO UPDATE SET revision=greatest({t}.revision,excluded.revision)
        """).format(t=qualified("changes")), (limit,)).rowcount
