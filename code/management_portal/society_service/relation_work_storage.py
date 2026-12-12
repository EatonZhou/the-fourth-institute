"""Workspace handoff and context absorption progress; Resident state is a view."""
from __future__ import annotations

from management_common.database.time import decode_times
from management_common.json_columns import json_text
from management_common.location_records import located_record

KINDS = ("handoff", "absorption")
COLUMNS = {"workspace_handoff_work": ("lineage_id", "edge_id", "progress_json", "kind")}
RECOVERY_INDEXES = {
    "absorption_pending_recovery_idx": "ON workspace_handoff_work(lineage_id,edge_id) WHERE kind='absorption' AND COALESCE(progress_json->>'target_message_id','')<>''",
}


def recovery_lineage_ids(connection):
    return {row["lineage_id"] for row in connection.execute("""
        SELECT w.lineage_id FROM workspace_handoff_work w
        JOIN lineage_edges e ON e.edge_id=w.edge_id AND e.lineage_id=w.lineage_id
        WHERE w.kind='absorption' AND COALESCE(w.progress_json->>'target_message_id','')<>''
            AND e.edge_type='absorption'
    """).fetchall()}


def create_schema(connection):
    connection.execute("""CREATE TABLE workspace_handoff_work(
        lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        edge_id TEXT NOT NULL, progress_json JSONB NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('handoff','absorption')),
        PRIMARY KEY(lineage_id,edge_id,kind))""")
    for name, definition in RECOVERY_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def read(connection, lineage_id):
    rows = connection.execute("SELECT kind,edge_id,progress_json FROM workspace_handoff_work WHERE lineage_id=%s",
                              (lineage_id,)).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row['edge_id'], {})[row['kind']] = located_record(row['progress_json'])
    return result


def put(connection, lineage_id, before, after):
    for kind in KINDS:
        old = {key: value[kind] for key, value in before.items() if kind in value}
        new = {key: value[kind] for key, value in after.items() if kind in value}
        removed = list(old.keys() - new.keys())
        if removed:
            connection.execute("DELETE FROM workspace_handoff_work WHERE lineage_id=%s AND kind=%s AND edge_id=ANY(%s)", (lineage_id, kind, removed))
        changed = [(lineage_id, key, kind, json_text(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))
                   for key, value in new.items() if old.get(key) != value]
        if changed:
            connection.executemany("INSERT INTO workspace_handoff_work(lineage_id,edge_id,kind,progress_json) VALUES(%s,%s,%s,%s) "
                                   "ON CONFLICT(lineage_id,edge_id,kind) "
                                   "DO UPDATE SET progress_json=excluded.progress_json", changed)
            if kind == "absorption" and any(value.get("target_message_id") for value in new.values()):
                from .background_tasks import schedule_program
                schedule_program(connection, lineage_id)


def observation_status(status):
    return status if status in {"preparing", "queued", "running"} else "idle"


def resident_observations(connection, lineage_id):
    from management_portal.execution import transaction_facts
    rows = connection.execute(f"""
        SELECT n.node_id,e.execution_id,e.status,e.created_at,e.started_at,e.finished_at,e.message_id,
            CASE WHEN e.status='failed' AND s.state='failed' AND s.updated_at>=e.created_at
                 THEN LEFT(s.error_json->>'message',2000) ELSE '' END AS error,
            CASE WHEN e.status='failed' AND s.state='failed' AND s.updated_at>=e.created_at
                 THEN LEFT(s.error_json->>'code',120) ELSE '' END AS error_code
        FROM lineage_nodes n JOIN residents r ON r.resident_id=n.node_id
        JOIN {transaction_facts.current_execution_facts()} e ON e.agent_id=n.node_id
        LEFT JOIN conversation_input_states s ON s.resident_id=n.node_id AND s.message_id=e.message_id AND e.status='failed'
        WHERE n.lineage_id=%s AND n.node_type='resident'
    """, (lineage_id,)).fetchall()
    return {row["node_id"]: {
        "status": observation_status(row["status"]),
        "last_execution": decode_times({key: row[key] for key in ("execution_id", "status", "created_at", "started_at", "finished_at", "message_id", "error", "error_code")}, {"created_at", "started_at", "finished_at"}),
    } for row in rows}
