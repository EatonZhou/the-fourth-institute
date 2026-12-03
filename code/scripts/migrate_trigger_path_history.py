"""Offline v16 trigger-path cutover. Stop all writers before --apply, keep them
stopped across retries, and take a database backup before retiring legacy tables.
Pass the destination DSN through EF77_DATABASE_URL. Default mode only previews
Resident corrections. Each page and its continuation key commit together.
"""
import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

TERMINAL = {"completed", "failed", "cancelled", "skipped"}
CUTOFF = "2026-12-03 00:55:00+08"
CORRECTIONS = """
SELECT s.step_id,s.status old,i.state new,i.updated_at,first_turn.started_at
FROM trigger_path_steps s JOIN conversation_input_states i
 ON i.resident_id=s.node_id AND i.message_id=s.input_message_id
CROSS JOIN LATERAL (
 SELECT min(e.started_at) started_at FROM agent.executions e
 JOIN (SELECT execution_id FROM agent.execution_inputs WHERE message_id=s.input_message_id
       UNION SELECT execution_id FROM trigger_path_execution_links WHERE step_id=s.step_id) x USING(execution_id)
 WHERE e.agent_id=s.node_id
) first_turn
WHERE s.kind='resident' AND s.finished_at IS NOT NULL AND s.created_at < %s
 AND i.state IN ('completed','failed','cancelled')
 AND (s.status,s.finished_at,s.started_at) IS DISTINCT FROM (i.state,i.updated_at,first_turn.started_at)
"""


def compact(result):
    if "calls" not in result:
        return result
    from management_portal.society_service.lineage.effect_script_journal import compact_call_record

    calls = result["calls"]
    if isinstance(calls, dict) and any(v.get("position", k) != k for k, v in calls.items()):
        raise ValueError("Effect call position differs from key")
    return {**result, **compact_call_record(result)}


def initialize(db):
    db.execute("""ALTER TABLE trigger_paths ADD COLUMN IF NOT EXISTS result_json jsonb NOT NULL DEFAULT '{}'""")
    db.execute("""ALTER TABLE trigger_path_steps ADD COLUMN IF NOT EXISTS source_step_id text,
                  ADD COLUMN IF NOT EXISTS wire_id text NOT NULL DEFAULT ''""")
    db.execute("""CREATE TABLE IF NOT EXISTS trigger_path_work(trigger_path_id text PRIMARY KEY REFERENCES trigger_paths(trigger_path_id),
                  lineage_id text NOT NULL, checkpoint_json jsonb NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ef77_cutover_progress(singleton boolean PRIMARY KEY CHECK(singleton),
                  after_id text NOT NULL)""")
    db.execute("INSERT INTO ef77_cutover_progress VALUES(true,'') ON CONFLICT DO NOTHING")


def owners(db, path, steps):
    inputs = {s["input_message_id"] for s in steps if s["kind"] == "resident"}
    receipts = {(r["resident_id"], r["message_id"]): r for r in db.execute(
        "SELECT * FROM conversation_input_states WHERE message_id=ANY(%s) AND resident_id=ANY(%s)",
        (list(inputs), [s["node_id"] for s in steps if s["kind"] == "resident"]))} if inputs else {}
    queue = {(r["wire_id"], r["delivery_json"]["cursor"]): r["delivery_json"] for r in db.execute(
        """SELECT wire_id,delivery_json FROM pending_event_deliveries WHERE lineage_id=%s
           AND delivery_json #>> '{event,payload,trigger_path_id}'=%s""", (path["lineage_id"], path["trigger_path_id"]))}
    effects = {r["activation_key"]: r["checkpoint_json"] for r in db.execute(
        "SELECT activation_key,checkpoint_json FROM effect_work WHERE lineage_id=%s",
        (path["lineage_id"],))}
    return receipts, queue, effects


def serialize_step(s):
    doc = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in s.items() if v is not None}
    doc["checkpoint"] = doc.pop("checkpoint_json")
    doc["result"] = doc.pop("result_json")
    return doc


def transform(db, path, steps, edges, corrections, at, changes, deletes, paths, work):
    active = path["status"] == "active"
    receipts, queue, effects = owners(db, path, steps) if active else ({}, {}, {})
    roots = {s["step_id"] for s in steps if s["kind"] == "event"}
    targets = defaultdict(list)
    transport = defaultdict(list)
    for s in steps:
        edge = edges.get(s["step_id"], {})
        s["wire_id"] = edge.get("wire_id") or ""
        source = edge.get("source_step_id")
        s["source_step_id"] = source if source not in roots else None
        if s["kind"] == "operator" and s["wire_id"] == s["node_id"]:
            transport[s["node_id"]].append(s)
        elif s["wire_id"]:
            targets[s["wire_id"]].append(s)
    moved = {}
    remove = set(roots)
    for wire, deliveries in transport.items():
        if len(deliveries) == len(targets[wire]) == 1:
            d = deliveries[0]
            if d["status"] == "completed" and not d["result_json"] and not any(
                    child["source_step_id"] == d["step_id"] for child in steps):
                moved[targets[wire][0]["step_id"]] = d["created_at"]
                remove.add(d["step_id"])
    checkpoint = {"steps": {}, "deliveries": {}, "outbox": {}, "dispatch_done": True,
                  "result": {}, "revision": path["revision"] + 1, "status": "completed", "finished_at": None}
    changed_resident = False
    statuses = set()
    times = []
    for s in steps:
        sid = s["step_id"]
        original = dict(s)
        correction = corrections.get(sid)
        if correction:
            s.update(status=correction["new"], started_at=correction["started_at"], finished_at=correction["updated_at"])
            changed_resident = True
        if s["kind"] == "event":
            result = dict(s["result_json"])
            if result.get("error"):
                result["dispatch_failed"] = s["status"] == "failed"
            checkpoint.update(dispatch_done=s["status"] in TERMINAL, result=result)
        elif active and s["kind"] == "resident":
            r = receipts.get((s["node_id"], s["input_message_id"]))
            if not r and s["status"] not in TERMINAL:
                raise ValueError(f"Missing input receipt for {sid}")
            if r:
                state = r["state"]
                if state in TERMINAL and (s["status"] not in TERMINAL or correction):
                    s.update(status=state, finished_at=r["updated_at"])
                elif state not in TERMINAL and (s["status"] not in TERMINAL or s["created_at"] < datetime.fromisoformat(CUTOFF)):
                    s.update(status="pending" if state == "queued" else state, finished_at=None,
                             started_at=None if state == "queued" else s["started_at"] or r["updated_at"])
            s["checkpoint_json"] = {k: v for k, v in s["checkpoint_json"].items() if k != "recovery_blocked"}
        elif active and s["status"] not in TERMINAL and s in transport.get(s["node_id"], []):
            delivery = queue.get((s["node_id"], s["activation_key"]))
            if delivery:
                checkpoint["deliveries"][sid] = {
                    "step_id": sid, "wire_id": s["node_id"], "event_id": delivery["event"]["id"],
                    "queued_at": delivery["queued_at"], "cursor": delivery["cursor"],
                }
                remove.add(sid)
            else:
                s.update(status="cancelled", finished_at=at, result_json={"error": "Queued delivery was removed"})
        elif active and s["kind"] == "effect" and s["status"] not in TERMINAL:
            journal = effects.get(s["activation_key"], {})
            uncertain = any(c.get("status") in {"executing", "unresolved"} for c in journal.get("calls", {}).values())
            retryable = any(wire == journal.get("source_wire_id") and d["event"]["id"] == journal.get("event_id")
                            for (wire, cursor), d in queue.items())
            if not (uncertain or retryable):
                reason = "Interrupted activation has no retryable delivery"
                result = {**s["result_json"], "failure": {"reason": reason, "occurred_at": at.isoformat()}}
                if journal:
                    from management_portal.society_service.lineage.effect_script_journal import call_summary

                    result["calls"] = call_summary(journal)
                s.update(status="cancelled", finished_at=at, result_json=result)
        if s["kind"] == "effect":
            s["result_json"] = compact(s["result_json"])
        statuses.add(s["status"])
        if s["finished_at"]:
            times.append(s["finished_at"])
        if sid in remove:
            deletes.append((sid,))
            continue
        s["created_at"] = moved.get(sid, s["created_at"])
        if active and (s["kind"] == "resident" or s["status"] not in TERMINAL):
            checkpoint["steps"][sid] = serialize_step(s)
        if original != s or s["wire_id"] or s["source_step_id"] or s["checkpoint_json"]:
            changes.append((s["source_step_id"], s["wire_id"], s["created_at"], s["started_at"], s["finished_at"],
                            s["status"], Jsonb(s["result_json"]), sid))
    status = "failed" if "failed" in statuses else "cancelled" if "cancelled" in statuses else "completed"
    end = max(times, default=path["occurred_at"])
    checkpoint.update(status=status, finished_at=end.isoformat())
    if active and any(s["kind"] == "resident" and s["status"] == "completed" for s in steps):
        from management_portal.society_service.lineage.path_notifications import finished_items_in

        notices = finished_items_in(db, path["lineage_id"], path["trigger_path_id"],
                                    [s for s in steps if s["kind"] == "resident"], end.isoformat())
        checkpoint["outbox"].update(notices)
    if active and (statuses - TERMINAL or checkpoint["deliveries"] or not checkpoint["dispatch_done"]):
        work.append((path["trigger_path_id"], path["lineage_id"], Jsonb(checkpoint)))
    elif active or changed_resident:
        path.update(status=status, finished_at=end)
        if active and status == "failed":
            checkpoint["outbox"]["failed_path"] = {"kind": "failed_path"}
        if checkpoint["outbox"]:
            checkpoint["closed"] = True
            work.append((path["trigger_path_id"], path["lineage_id"], Jsonb(checkpoint)))
    if path["status"] != "active" and (checkpoint["result"] or active or changed_resident):
        paths.append((path["status"], path["finished_at"], Jsonb(checkpoint["result"]), checkpoint["revision"], path["trigger_path_id"]))


def migrate_page(db, batch):
    cursor = db.execute("SELECT after_id FROM ef77_cutover_progress FOR UPDATE").fetchone()["after_id"]
    page = list(db.execute("SELECT trigger_path_id,lineage_id,occurred_at,revision,status,finished_at FROM trigger_paths "
                           "WHERE trigger_path_id>%s ORDER BY trigger_path_id LIMIT %s", (cursor, batch)))
    if not page:
        return False
    ids = [p["trigger_path_id"] for p in page]
    steps = defaultdict(list)
    for s in db.execute("SELECT * FROM trigger_path_steps WHERE trigger_path_id=ANY(%s)", (ids,)):
        steps[s["trigger_path_id"]].append(s)
    edges = {}
    for e in db.execute("SELECT * FROM trigger_path_step_edges WHERE trigger_path_id=ANY(%s)", (ids,)):
        if e["target_step_id"] in edges:
            raise ValueError("Multiple predecessors for " + e["target_step_id"])
        edges[e["target_step_id"]] = e
    corrections = {r["step_id"]: r for r in db.execute(CORRECTIONS + " AND s.trigger_path_id=ANY(%s)", (CUTOFF, ids))}
    changes, deletes, paths, work = [], [], [], []
    at = db.execute("SELECT now() AS at").fetchone()["at"]
    for path in page:
        transform(db, path, steps[path["trigger_path_id"]], edges, corrections, at, changes, deletes, paths, work)
    if deletes:
        deleted = [key for key, in deletes]
        db.execute("DELETE FROM trigger_path_step_edges WHERE trigger_path_id=ANY(%s) AND "
                   "(target_step_id=ANY(%s) OR source_step_id=ANY(%s))", (ids, deleted, deleted))
        db.execute("DELETE FROM trigger_path_steps WHERE step_id=ANY(%s)", (deleted,))
    with db.cursor() as cur:
        cur.executemany("""UPDATE trigger_path_steps SET source_step_id=%s,wire_id=%s,created_at=%s,started_at=%s,
                        finished_at=%s,status=%s,result_json=%s,checkpoint_json='{}' WHERE step_id=%s""", changes)
        cur.executemany("UPDATE trigger_paths SET status=%s,finished_at=%s,result_json=%s,revision=%s WHERE trigger_path_id=%s", paths)
        cur.executemany("INSERT INTO trigger_path_work VALUES(%s,%s,%s)", work)
    db.execute("UPDATE ef77_cutover_progress SET after_id=%s", (ids[-1],))
    return True


def backfill_component_views(db):
    """Initialize live components before retiring the legacy lookup indexes."""
    db.execute("""
        INSERT INTO component_work(lineage_id,operator_id,checkpoint_json)
        SELECT n.lineage_id,n.node_id,jsonb_build_object('latest_effect',
            jsonb_build_object('status',s.status,'finished_at',s.finished_at,'step_id',s.step_id))
        FROM lineage_nodes n CROSS JOIN LATERAL (
            SELECT s.step_id,s.status,s.finished_at FROM trigger_path_steps s
            JOIN trigger_paths p USING(trigger_path_id)
            WHERE s.kind='effect' AND s.node_id=n.node_id AND p.lineage_id=n.lineage_id
              AND s.status IN ('completed','failed','cancelled')
            ORDER BY s.finished_at DESC,s.step_id DESC LIMIT 1
        ) s WHERE n.node_type='effect' AND n.deleted_at IS NULL
        ON CONFLICT(lineage_id,operator_id) DO UPDATE
        SET checkpoint_json=component_work.checkpoint_json || excluded.checkpoint_json
    """)
    db.execute("""
        WITH groups AS (
            SELECT DISTINCT lineage_id,config_json->>'traversal_group' AS name FROM lineage_edges
            WHERE deleted_at IS NULL AND config_json->>'traversal_group'<>''
        )
        INSERT INTO component_work(lineage_id,operator_id,checkpoint_json)
        SELECT g.lineage_id,g.name,jsonb_build_object('traversal_count',latest.count)
        FROM groups g CROSS JOIN LATERAL (
            SELECT input_json #> ARRAY['payload','trigger_traversals',g.name] AS count
            FROM trigger_paths WHERE lineage_id=g.lineage_id
            AND (input_json #> '{payload,trigger_traversals}') ? g.name
            ORDER BY occurred_at DESC, trigger_path_id DESC LIMIT 1
        ) latest WHERE jsonb_typeof(latest.count)='number' AND latest.count::text ~ '^[0-9]+$'
        ON CONFLICT(lineage_id,operator_id) DO UPDATE
        SET checkpoint_json=component_work.checkpoint_json || excluded.checkpoint_json
    """)


def verify_backfill(db):
    """Reject incomplete work or causal history before dropping the old relations."""
    checks = {
        "legacy event step": "SELECT step_id FROM trigger_path_steps WHERE kind='event'",
        "missing active checkpoint": """SELECT p.trigger_path_id FROM trigger_paths p
            LEFT JOIN trigger_path_work w USING(trigger_path_id)
            WHERE p.status='active' AND w.trigger_path_id IS NULL""",
        "inconsistent checkpoint owner": """SELECT w.trigger_path_id FROM trigger_path_work w
            JOIN trigger_paths p USING(trigger_path_id) WHERE w.lineage_id<>p.lineage_id OR
            (p.status<>'active' AND coalesce(w.checkpoint_json->'outbox','{}')='{}')""",
        "missing predecessor": """SELECT s.step_id FROM trigger_path_steps s
            WHERE s.source_step_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM trigger_path_steps parent WHERE parent.step_id=s.source_step_id
                    AND parent.trigger_path_id=s.trigger_path_id)""",
        "unconverted causal edge": """SELECT e.target_step_id FROM trigger_path_step_edges e
            LEFT JOIN trigger_path_steps s ON s.step_id=e.target_step_id
            WHERE s.trigger_path_id IS DISTINCT FROM e.trigger_path_id
            OR s.source_step_id IS DISTINCT FROM e.source_step_id
            OR s.wire_id IS DISTINCT FROM coalesce(e.wire_id,'')""",
    }
    for condition, query in checks.items():
        mismatch = db.execute(query + " LIMIT 1").fetchone()
        if mismatch:
            raise ValueError(f"Cannot retire history with {condition}: {mismatch}")


def migrate(db, *, apply=False, batch=500):
    if batch < 1:
        raise ValueError("batch must be positive")
    db.execute("SET search_path TO society, pg_catalog")
    db.execute("SELECT pg_advisory_lock(hashtextextended('ef77_history',0))")
    try:
        if not db.execute("SELECT to_regclass('trigger_path_step_edges') AS t").fetchone()["t"]:
            if db.execute("SELECT to_regclass('trigger_path_work') AS t").fetchone()["t"]:
                return []
            raise ValueError("Missing legacy trigger-path schema")
        missing = db.execute("""SELECT l.step_id,l.execution_id FROM trigger_path_execution_links l
            JOIN trigger_path_steps s USING(step_id) WHERE NOT EXISTS (
                SELECT 1 FROM agent.execution_inputs i JOIN agent.executions e USING(execution_id)
                WHERE i.execution_id=l.execution_id AND i.message_id=s.input_message_id AND e.agent_id=s.node_id)
            LIMIT 1""").fetchone()
        if missing:
            raise ValueError(f"Execution association cannot be reconstructed: {missing}")
        report = list(db.execute("SELECT old,new,count(*) AS rows FROM (" + CORRECTIONS +
                                 ") c GROUP BY old,new ORDER BY old,new", (CUTOFF,)))
        print(json.dumps(report), flush=True)
        if apply:
            with db.transaction():
                initialize(db)
            while True:
                with db.transaction():
                    if not migrate_page(db, batch):
                        break
            with db.transaction():
                verify_backfill(db)
                backfill_component_views(db)
                db.execute("DROP TABLE trigger_path_step_edges, trigger_path_execution_links")
                for constraint in db.execute("""SELECT conname FROM pg_constraint
                    WHERE conrelid='trigger_path_steps'::regclass AND contype='u' AND
                    pg_get_constraintdef(oid) IN ('UNIQUE (trigger_path_id, step_id)',
                                                  'UNIQUE (trigger_path_id, kind, node_id, activation_key)')"""):
                    db.execute(sql.SQL("ALTER TABLE trigger_path_steps DROP CONSTRAINT {}").format(sql.Identifier(constraint["conname"])))
                for index in ("trigger_paths_active_idx", "trigger_path_steps_unblocked_idx", "trigger_path_steps_effect_latest_idx",
                              "trigger_paths_payload_idx", "trigger_paths_finished_idx", "trigger_paths_cancelled_idx"):
                    db.execute(sql.SQL("DROP INDEX IF EXISTS {}").format(sql.Identifier(index)))
                db.execute("ALTER TABLE trigger_path_steps DROP COLUMN checkpoint_json")
                db.execute("DROP TABLE ef77_cutover_progress")
        return report
    finally:
        db.execute("SELECT pg_advisory_unlock(hashtextextended('ef77_history',0))")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply after taking backup and stopping all writers")
    parser.add_argument("--batch", type=int, default=500, help="paths in one transaction")
    args = parser.parse_args()
    with psycopg.connect(os.environ["EF77_DATABASE_URL"], autocommit=True, row_factory=dict_row) as db:
        migrate(db, apply=args.apply, batch=args.batch)
