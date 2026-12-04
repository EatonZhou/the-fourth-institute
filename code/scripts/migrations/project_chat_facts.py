"""Install Chat's write-time projection during the coordinated AgentData cutover.

Run as a module from code/. Dry-run is read-only. Install is one transaction.
Backfill commits one locked trace at a time, so interruption resumes at the
remaining revision marks. Live readers and writers use the same reconciliation.
"""
from __future__ import annotations

import argparse
import json

from management_common.portal.database import portal_database
from management_portal.execution.chat import placement_storage, position_index, transform_index


def inspect(c):
    names = ("sequences", "chat_message_positions", "segments", "agent_artifacts", "agents",
             "segment_relations", "execution_inputs", "operation_positions", "agent_operations")
    tables = c.execute(
        """SELECT relname, pg_has_role(relowner,'USAGE') AS owned FROM pg_class
           WHERE relnamespace=current_schema()::regnamespace AND relname=ANY(%s) AND relkind='r'""",
        (list(names),),
    ).fetchall()
    if {r["relname"] for r in tables} != set(names):
        raise ValueError("The selected schema does not contain the AgentData projection sources")
    if not all(r["owned"] for r in tables) or not c.execute(
        "SELECT has_schema_privilege(current_schema(),'CREATE')"
    ).fetchone()[0]:
        raise PermissionError("The migration role must manage the AgentData schema and source tables")
    columns = c.execute(
        """SELECT attname FROM pg_attribute WHERE attrelid='chat_message_positions'::regclass
           AND attnum>0 AND NOT attisdropped"""
    ).fetchall()
    extra = set(placement_storage.FACT_COLUMNS) | set(placement_storage.RESULT_COLUMNS)
    found = {r["attname"] for r in columns} & extra
    if found and found != extra:
        raise ValueError("Partial Chat placement schema")
    modern = bool(found)
    if modern:
        # Validate required storage, functions and view columns by binding real reads.
        c.execute("SELECT work_execution,context_request FROM chat_positions LIMIT 0")
        c.execute("SELECT message_id,target_segment_key FROM chat_transform_sources LIMIT 0")
        if not c.execute("SELECT to_regprocedure('project_chat_placement(bigint,bigint,text[],bigint)') IS NOT NULL").fetchone()[0]:
            raise ValueError("Missing Chat placement writer")
        pending = c.execute(f"SELECT count(*) FROM sequences WHERE {position_index.BEHIND}").fetchone()[0]
    else:
        # Bind the actual current-source queries, including JSON paths, in the same schema.
        c.execute("EXPLAIN " + position_index.SEGMENT_ROWS, ("",))
        c.execute("EXPLAIN " + position_index.NOTICE_ROWS, ("",))
        pending = None
    counts = c.execute(
        "SELECT count(*) FILTER (WHERE source_kind='sync') AS legacy_marks,"
        "count(*) FILTER (WHERE source_kind='segment') AS segments,"
        "count(*) FILTER (WHERE source_kind='notice') AS notices FROM chat_message_positions"
    ).fetchone()
    if modern and counts["legacy_marks"]:
        raise ValueError("Current layout still has legacy Chat marks")
    return {"layout": "current" if modern else "legacy", "pending": pending, **dict(counts)}


def install(c):
    c.execute("LOCK TABLE sequences,chat_message_positions,segment_relations,execution_inputs IN SHARE ROW EXCLUSIVE MODE")
    before = inspect(c)
    if before["layout"] == "current":
        return before
    c.executescript(position_index.SEQUENCE_DDL)
    columns = placement_storage.FACT_COLUMNS | placement_storage.RESULT_COLUMNS
    c.execute("ALTER TABLE chat_message_positions " + ", ".join(f"ADD COLUMN {k} {v}" for k,v in columns.items()))
    # Rebuild every populated projection, including traces whose older writer
    # left no rows at all. Fully empty, current traces require no backfill.
    c.execute("""
        UPDATE sequences s SET projected_chat_revision=-1 WHERE
            EXISTS (SELECT FROM chat_message_positions p WHERE p.sequence_key=s.sequence_key AND p.source_kind<>'sync')
            OR NOT EXISTS (SELECT FROM chat_message_positions p WHERE p.sequence_key=s.sequence_key
                           AND p.source_kind='sync' AND p.source_key=position_key('__sync__') AND p.message_id=s.xmin::text)
    """)
    c.execute("""
        UPDATE sequences s SET chat_floor=f.ordinal FROM (
            SELECT p.sequence_key,max(p.ordinal) ordinal FROM operation_positions p JOIN agent_operations o USING(operation_id)
            WHERE o.kind='context_reset' GROUP BY p.sequence_key
        ) f WHERE s.sequence_key=f.sequence_key
    """)
    c.execute("DELETE FROM chat_message_positions WHERE source_kind='sync'")
    c.execute("DROP INDEX IF EXISTS chat_message_positions_mark_idx")
    c.execute("""ALTER TABLE chat_message_positions DROP CONSTRAINT chat_message_positions_source_kind_check,
        ADD CHECK (source_kind IN ('segment','notice'))""")
    c.execute(position_index.POSITION_VIEW.replace("CREATE VIEW", "CREATE OR REPLACE VIEW", 1))
    # Remove the obsolete sync-row predicates from existing partial indexes.
    rebuilt = ("chat_message_positions_identity_idx", "chat_message_positions_recipient_idx", "chat_message_positions_reply_idx")
    for name in rebuilt:
        c.execute(f"DROP INDEX {name}")
    for name in (*placement_storage.INDEXES, *rebuilt):
        definition = position_index.INDEX_SQL[name]
        c.execute(f"CREATE INDEX {name} {definition}")
    c.executescript(placement_storage.DDL + transform_index.TABLE + transform_index.TRIGGER + transform_index.BACKFILL_FUNCTION)
    c.execute("SELECT backfill_chat_transform_sources()")
    c.execute("ANALYZE chat_transform_sources")
    return inspect(c)


def backfill(db):
    with db.readonly_snapshot() as c:
        initial = inspect(c)
        if initial["layout"] != "current":
            raise ValueError("Install the current Chat schema before backfill")
        traces = [r["sequence_id"] for r in c.execute(
            f"SELECT sequence_id FROM sequences WHERE {position_index.BEHIND} ORDER BY sequence_key"
        ).fetchall()]
    for trace in traces:
        with db.transaction() as c:
            position_index.bring_current(c, trace)
    with db.readonly_snapshot() as c:
        after = inspect(c)
        if after["pending"]:
            raise RuntimeError(f"Chat backfill has {after['pending']} remaining traces")
        return after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    for action in ("dry-run", "install", "backfill", "apply"):
        mode.add_argument("--" + action, action="store_true")
    args = parser.parse_args()
    db = portal_database(schema="agent")
    if args.install or args.apply:
        with db.transaction() as c:
            print(json.dumps(install(c)), flush=True)
    if args.backfill or args.apply:
        print(json.dumps(backfill(db)))
    elif not args.install:
        with db.readonly_snapshot() as c:
            print(json.dumps(inspect(c)))


if __name__ == "__main__":
    main()
