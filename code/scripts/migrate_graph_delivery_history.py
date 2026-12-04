"""Reconcile the reviewed graph records during the coordinated Plan 183 cutover.

Preview is a read-only repeatable snapshot. Supply its JSON to --apply after
stopping writers. Path notifications stay in the durable outbox until the
coordinator resumes. A new candidate is never mistaken for a reviewed object.
"""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.portal.database import _database_schema, portal_database
from management_portal.society_service.graph import (
    delivery_budget,
    path_storage,
    paths,
    retirement,
)
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.lineage.path_notifications import finished_items_in


def candidates(c):
    wires = c.execute("""
        SELECT DISTINCT e.lineage_id,e.edge_id AS wire_id FROM lineage_edges e
        JOIN pending_event_deliveries d ON d.lineage_id=e.lineage_id AND d.wire_id=e.edge_id
        WHERE e.deleted_at IS NOT NULL ORDER BY 1,2""").fetchall()
    deliveries = c.execute("""
        SELECT d.lineage_id,d.wire_id,d.claim_token,d.delivery_json#>>'{event,payload,trigger_path_id}' AS path_id,
               d.delivery_json->>'cursor' AS cursor,d.delivery_json#>>'{event,id}' AS event_id
        FROM pending_event_deliveries d JOIN lineage_edges e ON (e.lineage_id,e.edge_id)=(d.lineage_id,d.wire_id)
        WHERE e.deleted_at IS NOT NULL ORDER BY 1,2,3""").fetchall()
    for d in deliveries:
        if not c.execute(
            """SELECT 1 FROM trigger_paths p JOIN trigger_path_work w USING(trigger_path_id)
            WHERE p.lineage_id=%s AND p.trigger_path_id=%s AND p.status='active' AND EXISTS
            (SELECT FROM jsonb_each(w.checkpoint_json->'deliveries') q WHERE q.value->>'wire_id'=%s
             AND q.key=%s AND q.value->>'event_id'=%s)""",
            (
                d["lineage_id"],
                d["path_id"],
                d["wire_id"],
                path_storage.step_id(
                    d["path_id"], "operator", d["wire_id"], d["cursor"]
                ),
                d["event_id"],
            ),
        ).fetchone():
            raise ValueError("Orphan delivery no longer matches its active path")
    loops = c.execute("""
        SELECT DISTINCT n.lineage_id,n.node_id FROM pending_event_deliveries d
        JOIN lineage_edges e ON (d.lineage_id,d.wire_id)=(e.lineage_id,e.edge_id)
        JOIN lineage_nodes n ON n.lineage_id=e.lineage_id AND n.node_id IN (e.source_node_id,e.target_node_id)
        JOIN component_work w ON (w.lineage_id,w.operator_id)=(n.lineage_id,n.node_id)
        WHERE n.node_type='loop' AND n.deleted_at IS NOT NULL AND e.deleted_at IS NOT NULL ORDER BY 1,2""").fetchall()
    infos = c.execute("""
        SELECT s.resident_id,s.message_id,t.trigger_path_id,t.step_id FROM conversation_input_states s JOIN resident_mailbox m
        USING(resident_id,message_id) JOIN trigger_path_steps t ON (t.node_id,t.input_message_id)=(s.resident_id,s.message_id)
        WHERE s.state='queued' AND m.place='info' AND t.kind='resident' AND t.status IN ('pending','waiting')
        ORDER BY 1,2,3,4""").fetchall()
    receipts = []
    for row in delivery_budget.reserved(c):
        outcome = delivery_budget.reservation_outcome(
            c, row["lineage_id"], row["wire_id"], row["message_id"], quiescent=True
        )
        receipts.append({**row, "outcome": outcome})
    service = '"' + _database_schema("service_invocations") + '"'
    calls = c.execute(f"""
        SELECT i.actor,i.surface,i.search_id,i.generation,f.reason FROM {service}.service_invocations i
        JOIN {service}.service_run_fences f USING(actor,surface,search_id,generation)
        WHERE i.status IN ('queued','running') AND f.reason IN ('cancelled','deleted','failed')
        ORDER BY 1,2,3,4""").fetchall()
    return {
        name: [dict(r) for r in rows]
        for name, rows in dict(
            wires=wires,
            deliveries=deliveries,
            loops=loops,
            infos=infos,
            receipts=sorted(receipts, key=lambda r: r["message_id"]),
            fenced_calls=calls,
        ).items()
    }


@path_storage.persist_notifications_only(finished_items_in)
def apply(c, reviewed, current):
    def selected(group):
        return [row for row in current[group] if row in reviewed[group]]

    if any(
        r not in reviewed["deliveries"]
        for r in current["deliveries"]
        if {"lineage_id": r["lineage_id"], "wire_id": r["wire_id"]} in selected("wires")
    ):
        raise RuntimeError(
            "A reviewed wire has additional deliveries; read the new preview"
        )
    for r in selected("loops"):
        c.execute(
            "DELETE FROM component_work WHERE lineage_id=%s AND operator_id=%s",
            (r["lineage_id"], r["node_id"]),
        )
    for r in selected("wires"):
        retirement.retire_wires_in(c, r["lineage_id"], [r["wire_id"]])
    for r in selected("infos"):
        args = (r["resident_id"], r["message_id"])
        receipt = c.execute(
            "SELECT updated_at FROM conversation_input_states WHERE resident_id=%s AND message_id=%s "
            "AND state='queued' FOR UPDATE",
            args,
        ).fetchone()
        if receipt:
            paths.input_state_changed_in(c, *args, "queued", receipt["updated_at"], step_id=r["step_id"])
    for r in selected("receipts"):
        args = (r["lineage_id"], r["wire_id"], r["message_id"])
        if r["outcome"] == "sent":
            delivery_budget.accept(*args, r["message_id"], notify=False)
        elif r["outcome"] == "release":
            delivery_budget.release(*args, notify=False)
    service = '"' + _database_schema("service_invocations") + '"'
    for r in selected("fenced_calls"):
        c.execute(
            f"""UPDATE {service}.service_invocations SET status=%s WHERE
            (actor,surface,search_id,generation)=(%s,%s,%s,%s) AND status IN ('running','queued')""",
            (
                "failed" if r["reason"] == "failed" else "cancelled",
                r["actor"],
                r["surface"],
                r["search_id"],
                r["generation"],
            ),
        )


def verify(c, reviewed):
    """Check the reviewed identities under one read-only snapshot after applying."""
    failures = []

    def check(group, row, query, params, expected):
        result = c.execute(query, params).fetchone()
        actual = result[0] if result else None
        if actual != expected:
            failures.append(dict(group=group, identity=row, expected=expected, actual=actual))

    for r in reviewed["deliveries"]:
        check("deliveries", r, "SELECT status FROM trigger_paths WHERE lineage_id=%s AND trigger_path_id=%s",
              (r["lineage_id"], r["path_id"]), "cancelled")
    for r in reviewed["wires"]:
        check("wires", r, "SELECT count(*) FROM pending_event_deliveries WHERE lineage_id=%s AND wire_id=%s",
              (r["lineage_id"], r["wire_id"]), 0)
    for r in reviewed["loops"]:
        check("loops", r, "SELECT count(*) FROM component_work WHERE lineage_id=%s AND operator_id=%s",
              (r["lineage_id"], r["node_id"]), 0)
    for r in reviewed["infos"]:
        check("infos", r, "SELECT status='completed' AND result_json#>>'{disposition,delivery}'='info' "
              "FROM trigger_path_steps WHERE (trigger_path_id,step_id,node_id,input_message_id)=(%s,%s,%s,%s)",
              (r["trigger_path_id"], r["step_id"], r["resident_id"], r["message_id"]), True)
    for r in reviewed["receipts"]:
        check("receipts", r, "SELECT status FROM wire_delivery_receipts WHERE (lineage_id,wire_id,message_id)=(%s,%s,%s)",
              (r["lineage_id"], r["wire_id"], r["message_id"]),
              {"held": "reserved", "release": None, "sent": "sent"}[r["outcome"]])
    service = '"' + _database_schema("service_invocations") + '"'
    for r in reviewed["fenced_calls"]:
        check("fenced_calls", r, f"SELECT status FROM {service}.service_invocations WHERE "
              "(actor,surface,search_id,generation)=(%s,%s,%s,%s)",
              (r["actor"], r["surface"], r["search_id"], r["generation"]),
              "failed" if r["reason"] == "failed" else "cancelled")
    return failures


def schema_preflight(c):
    # Validate reader/writer ownership at the source, before a maintenance stop.
    society, agent, invocations = (
        _database_schema(name) for name in ("society", "agent", "service_invocations")
    )
    permissions = [
        (society, name, command)
        for name, command in (
            ("lineage_edges", "TRIGGER"),
            ("trigger_paths", "UPDATE"),
            ("trigger_path_steps", "INSERT,UPDATE"),
            ("trigger_path_work", "UPDATE,DELETE"),
            ("pending_event_deliveries", "DELETE"),
            ("pending_expiry_notices", "DELETE"),
            ("component_work", "DELETE"),
            ("wire_delivery_receipts", "UPDATE,DELETE"),
            ("wire_delivery_budgets", "DELETE"),
        )
    ]
    permissions.extend(
        [
            (agent, "executions", "TRIGGER"),
            (agent, "execution_inputs", "TRIGGER"),
            (invocations, "service_invocations", "UPDATE"),
        ]
    )
    for owner, table, commands in permissions:
        for command in commands.split(","):
            if not c.execute(
                "SELECT has_table_privilege(%s,%s)", (f'"{owner}"."{table}"', command)
            ).fetchone()[0]:
                raise PermissionError(f"{command} on {owner}.{table} required")
    for owner in (agent, society):
        if not c.execute(
            "SELECT has_schema_privilege(%s,'CREATE')", (owner,)
        ).fetchone()[0]:
            raise PermissionError(f"Schema creation privilege missing on {owner}")


def install_schema():
    from management_portal.execution.agent_data import current_execution
    from management_portal.society_service.graph.path_storage import READ_INDEXES
    from management_portal.society_service.lineage import snapshot_cache

    with portal_database(schema="agent").transaction() as c:
        current_execution.install(c)
    database = get_lineage_data_store().database
    with database.transaction() as c:
        snapshot_cache.install(c, database.schema)
        name = "trigger_paths_instruction_idx"
        c.execute(f"CREATE INDEX IF NOT EXISTS {name} {READ_INDEXES[name]}")
        c.execute(
            "CREATE INDEX IF NOT EXISTS wire_reserved_idx ON wire_delivery_receipts(lineage_id) WHERE status='reserved'"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", type=Path, metavar="REVIEWED_PREVIEW")
    mode.add_argument("--verify", type=Path, metavar="REVIEWED_PREVIEW")
    args = parser.parse_args()
    reviewed_path = args.apply or args.verify
    reviewed = json.loads(reviewed_path.read_text()) if reviewed_path else None
    store = get_lineage_data_store()
    if args.verify:
        with store.database.readonly_snapshot() as c:
            failures = verify(c, reviewed)
        print(json.dumps({"verified": not failures, "mismatches": failures}, ensure_ascii=False, indent=2))
        return int(bool(failures))
    if args.apply:
        with store.database.readonly_snapshot() as c:
            schema_preflight(c)
        install_schema()
    with (
        store.database.transaction()
        if args.apply
        else store.database.readonly_snapshot()
    ) as c:
        schema_preflight(c)
        before = candidates(c)
        if args.apply:
            apply(c, reviewed, before)
            result = candidates(c)
        else:
            result = before
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
