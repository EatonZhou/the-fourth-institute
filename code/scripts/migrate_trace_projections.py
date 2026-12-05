"""Convert persisted Chat origins and install the notice lookup index offline.

With PORTAL_DATABASE_URL supplied by the operator, run without --apply for a
repeatable read-only preflight. Stop writers before --apply. Counts are for
typed envelope fields; quoted message text and Provider payloads are opaque.
"""
import argparse
import json
import os

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus


OLD = ["tfi.message-origin.v1", "tfi.message-origin.v2"]
CURRENT = "tfi.message-origin"
INDEX = "agent_artifacts_notice_message_idx"


def index_state(conn, schema):
    row = conn.execute("""
        SELECT t.relname, am.amname, i.indisvalid AND i.indisready AND NOT i.indisunique,
               i.indnkeyatts,i.indnatts, pg_get_expr(i.indexprs,i.indrelid),pg_get_expr(i.indpred,i.indrelid)
        FROM pg_class x JOIN pg_namespace ns ON ns.oid=x.relnamespace
        LEFT JOIN pg_index i ON i.indexrelid=x.oid LEFT JOIN pg_class t ON t.oid=i.indrelid
        LEFT JOIN pg_am am ON am.oid=x.relam WHERE ns.nspname=%s AND x.relname=%s
        """, (schema, INDEX)).fetchone()
    if row is None:
        return "missing"
    if tuple(row) != ("agent_artifacts", "btree", True, 1, 1,
                      "(metadata #>> '{message,message_id}'::text[])", "(kind = 'notice'::text)"):
        raise ValueError(f"Unexpected definition or invalid index {schema}.{INDEX}")
    return "ready"


def convert(conn, table, column, path, apply):
    col = sql.Identifier(column)
    count = sql.SQL("""
        SELECT count(*) FILTER (WHERE tag=ANY(%s)),count(*) FILTER (WHERE tag=%s)
        FROM (SELECT {} #>> %s AS tag FROM {}) tags
        """).format(col, table)
    args = (OLD, CURRENT, path)
    old, canonical = conn.execute(count, args).fetchone()
    if old and apply:
        result = conn.execute(sql.SQL("""
            UPDATE {} SET {}=jsonb_set({},%s,to_jsonb(%s::text),false) WHERE {} #>> %s=ANY(%s)
            """).format(table, col, col, col), (path, CURRENT, path, OLD))
        if result.rowcount != old or tuple(conn.execute(count, args).fetchone()) != (0, old + canonical):
            raise ValueError("Message origin count changed unexpectedly")
    return old


def convert_queued_messages(conn, table, column, array_key, apply):
    """Preserve queue order and every field outside the member's input envelope."""
    items = sql.SQL("jsonb_array_elements(CASE WHEN jsonb_typeof({c}->{k})='array' THEN {c}->{k} "
                    "ELSE '[]'::jsonb END) WITH ORDINALITY AS entry(item,n)").format(
                        c=sql.Identifier(column), k=sql.Literal(array_key))
    tag = sql.SQL("item#>>'{input_message,origin,schema}'")
    count = sql.SQL("SELECT count(*) FILTER (WHERE {tag}=ANY(%s)),count(*) FILTER (WHERE {tag}=%s) "
                    "FROM {table} CROSS JOIN LATERAL {items}").format(tag=tag, table=table, items=items)
    old, canonical = conn.execute(count, (OLD, CURRENT)).fetchone()
    if old and apply:
        update = sql.SQL("""
            UPDATE {table} SET {col}=jsonb_set({col},%s,(SELECT jsonb_agg(
                CASE WHEN {tag}=ANY(%s) THEN jsonb_set(item,'{{input_message,origin,schema}}',to_jsonb(%s::text),false)
                     ELSE item END ORDER BY n) FROM {items}),false)
            WHERE EXISTS (SELECT FROM {items} WHERE {tag}=ANY(%s))
            """).format(table=table, col=sql.Identifier(column), tag=tag, items=items)
        conn.execute(update, ([array_key], OLD, CURRENT, OLD))
        if tuple(conn.execute(count, (OLD, CURRENT)).fetchone()) != (0, old + canonical):
            raise ValueError("Queued input origin count changed unexpectedly")
    return old


def migrate(conn, agent_schema, society_schema, apply):
    if conn.info.transaction_status == TransactionStatus.IDLE:
        with conn.transaction():
            mode = "" if apply else " READ ONLY"
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + mode)
            return _migrate(conn, agent_schema, society_schema, apply)
    return _migrate(conn, agent_schema, society_schema, apply)


def _migrate(conn, agent_schema, society_schema, apply):
    locations = (
        (agent_schema, "segments", "metadata_json", "message.origin.schema"),
        (agent_schema, "agent_artifacts", "metadata", "message.origin.schema"),
        (society_schema, "resident_mailbox", "message_json", "origin.schema"),
        (society_schema, "resident_mailbox", "item_json", "input_message.origin.schema"),
        (society_schema, "resident_execution_work", "preparation_json", "input_message.origin.schema"),
        (society_schema, "resident_execution_work", "preparation_json", "effective_message.origin.schema"),
        (society_schema, "resident_execution_work", "preparation_json", "raw_message.origin.schema"),
        (society_schema, "conversation_events", "payload_json", "message.origin.schema"),
    )
    if apply:
        for schema, name in sorted({(schema, name) for schema, name, _, _ in locations}):
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(sql.Identifier(schema, name)))
    initial = index_state(conn, agent_schema)
    counts = {}
    for schema, name, column, path in locations:
        counts[".".join((schema, name, column, path))] = convert(
            conn, sql.Identifier(schema, name), column, path.split("."), apply)
    for col, key in (("preparation_json", "mailbox_members"), ("progress_json", "send_now_inputs")):
        counts[f"{society_schema}.resident_execution_work.{col}.{key}[].input_message.origin.schema"] = convert_queued_messages(
            conn, sql.Identifier(society_schema, "resident_execution_work"), col, key, apply)
    if apply and initial == "missing":
        conn.execute(sql.SQL("CREATE INDEX {} ON {} ((metadata#>>'{{message,message_id}}')) WHERE kind='notice'")
                     .format(sql.Identifier(INDEX), sql.Identifier(agent_schema, "agent_artifacts")))
    final = index_state(conn, agent_schema)
    if apply and final != "ready":
        raise ValueError("Notice lookup index missing")
    return {"applied": apply, "old_origins_at_start": counts, "index_before": initial, "index_after": final}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--agent-schema", default="agent")
    parser.add_argument("--society-schema", default="society")
    args = parser.parse_args()
    with psycopg.connect(os.environ["PORTAL_DATABASE_URL"], autocommit=True) as db:
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if args.apply else " READ ONLY"))
            print(json.dumps(migrate(db, args.agent_schema, args.society_schema, args.apply), sort_keys=True))
