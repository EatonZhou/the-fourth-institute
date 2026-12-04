"""Stage the receipt guard transition on the existing four partitions.

Run as a module using the target instance configuration. The publisher replaces
and drains all old worker processes before 'start'. 'status' is read only.
The final migration can call retire(conn) inside its stopped-service transaction.
"""
import argparse
import json
import re
from collections import defaultdict

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.hatg.receipt_schema import SERVICE_SCHEMAS, TABLE

# These are migration inputs even when the final runtime removes their names.
RETRY_GUARDS = "instruction_retry_guards"
STAGE_VIEW = "instruction_guard_stage_one"

CLOCK = "instruction_guard_dual_read_start"
FROZEN = "instruction_retry_guards_closed"
READER_GUARD = "instruction_guard_require_dual_reader"


def _parent(table):
    return f"{_database_schema('instruction_receipts')}.{table}"


def _owners():
    return {service: _database_schema(schema) for service, schema in SERVICE_SCHEMAS.items()}


def _layout(cur):
    owners = _owners()
    for table in (RETRY_GUARDS, TABLE):
        actual = cur.execute("""
            SELECT n.nspname, c.relname, pg_get_expr(c.relpartbound,c.oid)
              FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid
              JOIN pg_namespace n ON n.oid=c.relnamespace WHERE i.inhparent=to_regclass(%s)
        """, (_parent(table),)).fetchall()
        expected = {(schema, table, f"FOR VALUES IN ('{service}')") for service, schema in owners.items()}
        if set(actual) != expected:
            raise RuntimeError(f"Unexpected receipt partition layout for {table}: {actual}")
    return owners


def _enabled(cur, schema):
    return cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"{schema}.{STAGE_VIEW}",)).fetchone()[0]


def _freeze_present(cur):
    tables = [_parent(RETRY_GUARDS), *(f"{s}.{RETRY_GUARDS}" for s in _owners().values())]
    count, = cur.execute("""
        SELECT count(*) FROM pg_constraint WHERE conrelid=ANY(%s::regclass[])
           AND conname=%s AND pg_get_expr(conbin,conrelid)='false'
    """, (tables, FROZEN)).fetchone()
    return count == len(tables)


def _readers_guarded(cur):
    tables = [_parent(TABLE), *(f"{s}.{TABLE}" for s in _owners().values())]
    return cur.execute("""
        SELECT count(*) FROM pg_trigger WHERE tgrelid=ANY(%s::regclass[]) AND tgname=%s
          AND tgenabled IN ('A','O') AND tgfoid=to_regprocedure(%s)
    """, (tables, READER_GUARD, _parent(READER_GUARD) + "()")).fetchone()[0] == len(tables)


def _activation_lock(cur):
    conn = cur.connection
    if conn.autocommit and conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
        raise ValueError("Guard stage DDL requires an outer transaction")
    cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (_parent(CLOCK),))


def enable(conn):
    """Enable new writes together. All old processes must already be drained."""
    with conn.cursor(row_factory=tuple_row) as cur:
        _activation_lock(cur)
        owners = _layout(cur)
        parent = sql.Identifier(*_parent(RETRY_GUARDS).split("."))
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(parent))
        enabled = [_enabled(cur, schema) for schema in owners.values()]
        if all(enabled) and _freeze_present(cur) and _readers_guarded(cur):
            return
        if any(enabled) or _freeze_present(cur):
            raise RuntimeError("Partial guard activation")
        for schema in owners.values():
            ready = cur.execute("""
                SELECT indisvalid AND indisready AND indrelid=to_regclass(%s)
                  FROM pg_index WHERE indexrelid=to_regclass(%s)
            """, (f"{schema}.{TABLE}", f"{schema}.{TABLE}_expired_idx")).fetchone()
            if ready != (True,):
                raise RuntimeError(f"Missing expired receipt index on {schema}.{TABLE}")
            cur.execute(sql.SQL("CREATE VIEW {} AS SELECT request_digest, expired_at FROM {}").format(
                sql.Identifier(schema, STAGE_VIEW), sql.Identifier(schema, RETRY_GUARDS)))
        # Existing rows remain queryable with their original expiry. A legacy
        # pruning transaction cannot silently introduce a later expiry.
        cur.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} CHECK (false) NOT VALID").format(
            parent, sql.Identifier(FROZEN)))

        # Old binaries query only the digest table. Even after a mistaken
        # downgrade, they must never execute a keyed operation past a new fence.
        fn = sql.Identifier(*_parent(READER_GUARD).split("."))
        cur.execute(sql.SQL("""CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $body$
            BEGIN RAISE EXCEPTION 'Keyed instruction requires the stage-one dual reader'; END
            $body$""").format(fn))
        cur.execute(sql.SQL("""CREATE TRIGGER {} BEFORE INSERT ON {} FOR EACH ROW
            WHEN (NEW.request_key <> '' AND NEW.status='executing'
                  AND current_setting('portal.hatg_guard_reader',true) IS DISTINCT FROM 'dual_v1')
            EXECUTE FUNCTION {}()""").format(
            sql.Identifier(READER_GUARD), sql.Identifier(*_parent(TABLE).split(".")), fn))


def record_start(conn):
    """Sample the database clock after the four write switches have committed."""
    with conn.cursor(row_factory=tuple_row) as cur:
        _activation_lock(cur)
        owners = _layout(cur)
        if not _freeze_present(cur) or not _readers_guarded(cur):
            raise RuntimeError("Legacy writers are still enabled")
        for schema in owners.values():
            row = cur.execute("SELECT xmin <> pg_current_xact_id()::xid FROM pg_class WHERE oid=to_regclass(%s)",
                              (f"{schema}.{STAGE_VIEW}",)).fetchone()
            if row != (True,):
                raise RuntimeError("Commit all four write switches before recording the start")
        clock = _parent(CLOCK)
        if cur.execute("SELECT to_regclass(%s)", (clock,)).fetchone()[0] is None:
            when, = cur.execute("SELECT clock_timestamp()").fetchone()
            # The view stores one instant. Its dependency also prevents the
            # existing one-shot migration from accidentally dropping the parent.
            cur.execute(sql.SQL("CREATE VIEW {} AS SELECT {}::timestamptz AS started_at "
                                "FROM (SELECT count(*) FROM {} WHERE false) AS dependency").format(
                sql.Identifier(*clock.split(".")), sql.Literal(when),
                sql.Identifier(*_parent(RETRY_GUARDS).split("."))))


def dependencies(cur, table):
    """Catalog edges plus statically named trigger helpers (PL/pgSQL has no catalog edge)."""
    names = [_parent(table), *(f"{s}.{table}" for s in _owners().values())]
    views = cur.execute("""
        WITH RECURSIVE reached(oid) AS (
            SELECT unnest(%s::regclass[])::oid UNION
            SELECT r.ev_class FROM reached t JOIN pg_depend d ON d.refobjid=t.oid
             JOIN pg_rewrite r ON r.oid=d.objid
             WHERE d.classid='pg_rewrite'::regclass AND d.refclassid='pg_class'::regclass)
        SELECT DISTINCT n.nspname||'.'||c.relname, d.refobjid::regclass::text
          FROM reached t JOIN pg_depend d ON d.refobjid=t.oid JOIN pg_rewrite r ON r.oid=d.objid
          JOIN pg_class c ON c.oid=r.ev_class JOIN pg_namespace n ON n.oid=c.relnamespace
         WHERE d.classid='pg_rewrite'::regclass AND d.refclassid='pg_class'::regclass AND r.ev_class<>t.oid
    """, (names,)).fetchall()
    edges = [("view", view, source) for view, source in views]
    edges.extend(cur.execute("""
        SELECT 'foreign key', conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE contype='f' AND (conrelid=ANY(%s::regclass[]) OR confrelid=ANY(%s::regclass[]))
    """, (names, names)).fetchall())
    related = names + [view for view, _ in views]
    readers = {row[0] for row in cur.execute("""
        SELECT objid FROM pg_depend WHERE classid='pg_proc'::regclass AND refclassid='pg_class'::regclass
          AND refobjid=ANY(%s::regclass[])
    """, (related,))}
    routines = cur.execute("""
        SELECT p.oid,p.proname,p.oid::regprocedure::text,p.prosrc FROM pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
    """).fetchall()
    relation_names = {name.split(".")[-1].lower() for name in related}
    callers = defaultdict(set)
    overloads = defaultdict(set)
    for oid, name, _, _ in routines:
        overloads[name.lower()].add(oid)
    for oid, _, _, body in routines:
        body = body.lower()
        if relation_names.intersection(re.findall(r"[a-z_][a-z0-9_$]*", body)):
            readers.add(oid)
        for name in re.findall(r'([a-z_][a-z0-9_$]*)"?\s*\(', body):
            for called in overloads.get(name, ()):
                callers[called].add(oid)
    for caller, called in cur.execute("""
        SELECT objid,refobjid FROM pg_depend WHERE classid='pg_proc'::regclass AND refclassid='pg_proc'::regclass
    """):
        callers[called].add(caller)
    pending = list(readers)
    while pending:
        new = callers[pending.pop()] - readers
        readers.update(new)
        pending.extend(new)
    edges.extend(("routine", label, "review owner and callers") for oid, _, label, _ in routines if oid in readers)
    edges.extend(cur.execute("""
        SELECT 'trigger',tgrelid::regclass::text,tgname::text FROM pg_trigger WHERE NOT tgisinternal
          AND (tgrelid=ANY(%s::regclass[]) OR tgfoid=ANY(%s::oid[]))
    """, (related, list(readers))).fetchall())
    return sorted(set(edges))


def status(conn):
    with conn.cursor(row_factory=tuple_row) as cur:
        owners = _layout(cur)
        active = {service: _enabled(cur, schema) for service, schema in owners.items()}
        clock = _parent(CLOCK)
        has_clock = cur.execute("SELECT to_regclass(%s) IS NOT NULL", (clock,)).fetchone()[0]
        started = eligible = None
        elapsed = False
        if has_clock:
            started, eligible, elapsed = cur.execute(sql.SQL(
                "SELECT started_at, started_at + interval '168 hours', "
                "clock_timestamp() >= started_at + interval '168 hours' FROM {}"
            ).format(sql.Identifier(*clock.split(".")))).fetchone()
        still_fenced = dict(cur.execute(sql.SQL(
            "SELECT service,count(*) FROM {} WHERE expired_at >= statement_timestamp()-interval '168 hours' "
            "GROUP BY service"
        ).format(sql.Identifier(*_parent(RETRY_GUARDS).split(".")))).fetchall())
        edges = dependencies(cur, RETRY_GUARDS)
        own_views = {f"{schema}.{STAGE_VIEW}" for schema in owners.values()} | {clock}
        unexpected = [edge for edge in edges if edge[0] != "view" or edge[1] not in own_views]
        guarded = _readers_guarded(cur)
        frozen = _freeze_present(cur)
        return {"dual_read_new_guard_by_owner": active, "legacy_inserts_closed": frozen, "keyed_reservations_guarded": guarded, "started_at": started,
                "earliest_retirement": eligible, "database_time": cur.execute("SELECT clock_timestamp()").fetchone()[0],
                "unexpired_legacy_by_owner": {s: still_fenced.get(s, 0) for s in owners},
                "catalog_edges": edges, "unresolved_edges": unexpected,
                "retained_receipt_edges": dependencies(cur, TABLE),
                "may_retire": all(active.values()) and frozen and guarded and elapsed and not still_fenced and not unexpected}


def retire(conn):
    """Only in the final, quiesced transaction, before state_cutover_identity.migrate."""
    with conn.cursor(row_factory=tuple_row) as cur:
        _activation_lock(cur)
        parent = sql.Identifier(*_parent(RETRY_GUARDS).split("."))
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(parent))
        evidence = status(conn)
        if not evidence["may_retire"]:
            raise RuntimeError(f"Receipt retirement gate closed: {evidence}")
        cur.execute(sql.SQL("DROP VIEW {} RESTRICT").format(sql.Identifier(*_parent(CLOCK).split("."))))
        for schema in _owners().values():
            cur.execute(sql.SQL("DROP VIEW {} RESTRICT").format(sql.Identifier(schema, STAGE_VIEW)))
        cur.execute(sql.SQL("DROP TABLE {} RESTRICT").format(parent))
        cur.execute(sql.SQL("DROP TRIGGER {} ON {} RESTRICT").format(
            sql.Identifier(READER_GUARD), sql.Identifier(*_parent(TABLE).split("."))))
        cur.execute(sql.SQL("DROP FUNCTION {}() RESTRICT").format(sql.Identifier(*_parent(READER_GUARD).split("."))))
        return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "start"])
    args = parser.parse_args()
    with psycopg.connect(portal_database_url(), autocommit=True) as conn:
        if args.command == "start":
            with conn.transaction():
                enable(conn)
            with conn.transaction():
                record_start(conn)
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            print(json.dumps(status(conn), default=str, indent=2))


if __name__ == "__main__":
    main()
