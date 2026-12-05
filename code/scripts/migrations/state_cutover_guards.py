"""Retire the temporary receipt guards after transferring every still-effective fence."""
import re
from collections import defaultdict

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

from management_common.portal.database import _database_schema
from management_portal.hatg.receipt_schema import SERVICE_SCHEMAS, TABLE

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


def _protected():
    return sql.SQL("SELECT service, request_digest, expired_at FROM {} "
                   "WHERE expired_at >= transaction_timestamp() - interval '168 hours'").format(
        sql.Identifier(*_parent(RETRY_GUARDS).split(".")))


def _inventory(cur):
    # The legacy digest already encodes caller, instruction and key. Only the
    # partition supplies its owner. Hashing the digest again loses the identity.
    table = sql.Identifier(*_parent(TABLE).split("."))
    rows = cur.execute(sql.SQL("""
        WITH old AS MATERIALIZED ({}), problems AS (
            SELECT service,'invalid digest or time' AS reason FROM old
             WHERE request_digest !~ '^[0-9a-f]{{64}}$' OR NOT isfinite(expired_at)
            UNION ALL
            SELECT g.service,'inconsistent receipt fence' FROM old g JOIN {} r
              ON r.service=g.service AND r.caller='' AND r.instruction='' AND r.request_key=g.request_digest
             WHERE r.status<>'expired' OR r.updated_at<>g.expired_at OR r.scope_kind<>'' OR r.scope_id<>''
                OR r.fingerprint<>'' OR r.entry<>'' OR r.recovery_key<>''
                OR r.references_json<>'null'::jsonb OR r.error_json<>'null'::jsonb
            UNION ALL
            SELECT g.service,'instruction id collision' FROM old g JOIN {} r ON r.service=g.service
               AND r.instruction_id='expired-'||g.service||'-'||g.request_digest
             WHERE (r.caller,r.instruction,r.request_key)<>('','',g.request_digest)
            UNION ALL
            SELECT g.service,'live request also fenced' FROM {} r JOIN old g
              ON r.service=g.service AND r.status<>'expired' AND r.request_key<>''
             AND g.request_digest=encode(sha256(convert_to(r.caller||chr(31)||r.instruction||chr(31)||r.request_key,
                                                          'UTF8')), 'hex')
        )
        SELECT service,'protected',count(*) FROM old GROUP BY service UNION ALL
        SELECT service,reason,count(*) FROM problems GROUP BY service,reason
    """).format(_protected(), table, table, table)).fetchall()
    counts = dict.fromkeys(_owners(), 0)
    problems = []
    for service, reason, count in rows:
        if reason == "protected":
            counts[service] = count
        else:
            problems.append({"service": service, "reason": reason, "count": count})
    return counts, problems


def _unexpected_insert_hooks(cur):
    # This cutover inserts fence rows. Verify that no other writer reacts to
    # their insertion before attempting it, even inside the outer transaction.
    tables = [_parent(TABLE), *(f"{schema}.{TABLE}" for schema in _owners().values())]
    return cur.execute("""
        SELECT tgrelid::regclass::text,tgname::text FROM pg_trigger
         WHERE tgrelid=ANY(%s::regclass[]) AND NOT tgisinternal AND tgenabled<>'D' AND (tgtype & 4)<>0
           AND tgname<>%s
        UNION
        SELECT ev_class::regclass::text,rulename::text FROM pg_rewrite
         WHERE ev_class=ANY(%s::regclass[]) AND ev_type='3' AND ev_enabled<>'D'
        ORDER BY 1,2
    """, (tables, READER_GUARD, tables)).fetchall()


def status(conn):
    """Read-only preflight. A positive result is checked again under the DDL locks."""
    with conn.cursor(row_factory=tuple_row) as cur:
        owners = _layout(cur)
        active = {service: _enabled(cur, schema) for service, schema in owners.items()}
        clock = _parent(CLOCK)
        has_clock = cur.execute("SELECT to_regclass(%s) IS NOT NULL", (clock,)).fetchone()[0]
        started = None
        if has_clock:
            started, = cur.execute(sql.SQL("SELECT started_at FROM {}").format(
                sql.Identifier(*clock.split(".")))).fetchone()
        still_fenced, conflicts = _inventory(cur)
        edges = dependencies(cur, RETRY_GUARDS)
        own_views = {f"{schema}.{STAGE_VIEW}" for schema in owners.values()} | {clock}
        unexpected = [edge for edge in edges if edge[0] != "view" or edge[1] not in own_views]
        insert_hooks = _unexpected_insert_hooks(cur)
        guarded = _readers_guarded(cur)
        frozen = _freeze_present(cur)
        return {
            "dual_read_new_guard_by_owner": active,
            "legacy_inserts_closed": frozen,
            "keyed_reservations_guarded": guarded,
            "started_at": started,
            "database_time": cur.execute("SELECT transaction_timestamp()").fetchone()[0],
            "migration_conflicts": conflicts,
            "unreviewed_receipt_insert_hooks": insert_hooks,
            "unexpired_legacy_by_owner": still_fenced,
            "catalog_edges": edges,
            "unresolved_edges": unexpected,
            "retained_receipt_edges": dependencies(cur, TABLE),
            "may_retire": (all(active.values()) and frozen and guarded
                           and not conflicts and not unexpected and not insert_hooks),
        }


def retire(conn):
    """Transfer and retire old fences inside the quiesced identity migration transaction."""
    with conn.cursor(row_factory=tuple_row) as cur:
        _activation_lock(cur)
        parent = sql.Identifier(*_parent(RETRY_GUARDS).split("."))
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(parent))
        receipts = sql.Identifier(*_parent(TABLE).split("."))
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(receipts))
        evidence = status(conn)
        if not evidence["may_retire"]:
            raise RuntimeError(f"Receipt retirement gate closed: {evidence}")
        # Preserve any identical fence already written by a previous transfer.
        # Existing business receipts and their instruction IDs are never updated.
        cur.execute(sql.SQL("""
            INSERT INTO {} (service,instruction_id,caller,instruction,request_key,status,created_at,updated_at,
                            scope_kind,scope_id,entry,fingerprint,recovery_key,references_json,error_json)
            SELECT service,'expired-'||service||'-'||request_digest,'','',request_digest,'expired',expired_at,
                   expired_at,'','','','','','null','null' FROM ({}) g
             WHERE NOT EXISTS (SELECT 1 FROM {} r WHERE r.service=g.service AND r.caller='' AND r.instruction=''
                                 AND r.request_key=g.request_digest)
        """).format(receipts, _protected(), receipts))
        inserted = cur.rowcount
        # Compare identities and instants as sets, not just cardinalities. Use
        # the same transaction timestamp for selection, insertion and proof.
        matched = cur.execute(sql.SQL("""
            SELECT service, count(*) FROM (
                SELECT service,request_digest,expired_at FROM ({}) g INTERSECT
                SELECT service,request_key,updated_at FROM {} WHERE status='expired' AND caller='' AND instruction=''
                  AND scope_kind='' AND scope_id='' AND entry='' AND fingerprint='' AND recovery_key=''
                  AND references_json='null'::jsonb AND error_json='null'::jsonb
            ) verified GROUP BY service
        """).format(_protected(), receipts)).fetchall()
        verified = dict.fromkeys(_owners(), 0)
        verified.update(matched)
        if verified != evidence["unexpired_legacy_by_owner"]:
            raise ValueError(f"Unverified legacy receipt fences: {verified}")
        evidence["inserted_receipt_fences"] = inserted
        evidence["verified_fences_by_owner"] = verified
        cur.execute(sql.SQL("DROP VIEW IF EXISTS {} RESTRICT").format(sql.Identifier(*_parent(CLOCK).split("."))))
        for schema in _owners().values():
            cur.execute(sql.SQL("DROP VIEW {} RESTRICT").format(sql.Identifier(schema, STAGE_VIEW)))
        cur.execute(sql.SQL("DROP TABLE {} RESTRICT").format(parent))
        cur.execute(sql.SQL("DROP TRIGGER {} ON {} RESTRICT").format(
            sql.Identifier(READER_GUARD), sql.Identifier(*_parent(TABLE).split("."))))
        cur.execute(sql.SQL("DROP FUNCTION {}() RESTRICT").format(sql.Identifier(*_parent(READER_GUARD).split("."))))
        return evidence


def main():
    """Inspect the frozen four-owner layout before the joint migration."""
    import json
    from management_common.portal.database import portal_database_url

    with psycopg.connect(portal_database_url()) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        print(json.dumps(status(conn), default=str, indent=2))


if __name__ == "__main__":
    main()
