"""Trigger occurrences and their bounded, durable graph evaluation.

A work row serializes active progress. Path and step rows preserve history.
New events open new paths. Internal propagation stays in the current path. All changes join the caller's database transaction.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from management_common.terminal_status import TERMINAL_STATUSES as TERMINAL
from ..domain_ports import failure_notification_port
from ..invariant_locks import defer_until_state_unlock
from management_common.clock import utc_now_iso_millis
from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_common.database.time import instant, decode_times, iso_time


_offline_finished_items = ContextVar("path_offline_finished_items", default=None)


@contextmanager
def persist_notifications_only(finished_items_in):
    """Use the local notification contract and leave dispatch to a running coordinator."""
    token = _offline_finished_items.set(finished_items_in)
    try:
        yield
    finally:
        _offline_finished_items.reset(token)


STEP_TERMINAL = TERMINAL | {"skipped"}
STEP_KINDS = frozenset({"event", "operator", "effect", "resident"})
CAUSE_KINDS = frozenset({"input", "timer", "execution", "instruction", "step", "external"})
COLUMNS = {
    "trigger_paths": (
        "trigger_path_id", "lineage_id", "root_kind", "occurrence_id", "root_node_id",
        "cause_kind", "cause_id", "occurred_at", "input_json", "status", "finished_at", "revision", "result_json",
    ),
    "trigger_path_steps": (
        "step_id", "trigger_path_id", "node_id", "kind", "activation_key", "input_message_id",
        "status", "created_at", "started_at", "finished_at", "source_step_id", "wire_id", "result_json",
    ),
    "trigger_path_work": ("trigger_path_id", "lineage_id", "checkpoint_json"),
}


def encode(value: Any) -> str:
    return json_text(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def path_id(lineage_id: str, root_kind: str, occurrence_id: str) -> str:
    if root_kind not in {"event", "effect"} or not lineage_id or not occurrence_id:
        raise ValueError("A Trigger Path requires a Lineage and an Event occurrence or Effect activation")
    digest = hashlib.sha256(encode([lineage_id, root_kind, occurrence_id]).encode()).hexdigest()
    return "trigger_path_" + digest[:32]


def step_id(trigger_path_id: str, kind: str, node_id: str, activation_key: str) -> str:
    if kind not in STEP_KINDS or not all((trigger_path_id, node_id, activation_key)):
        raise ValueError("A Trigger Path step requires its path, node and activation identity")
    digest = hashlib.sha256(encode([trigger_path_id, kind, node_id, activation_key]).encode()).hexdigest()
    width = 12 if len(trigger_path_id.removeprefix("trigger_path_")) == 12 else 32
    return "trigger_step_" + digest[:width]


def create_schema(connection: Any) -> None:
    connection.execute("""CREATE TABLE trigger_paths (
        trigger_path_id TEXT PRIMARY KEY, lineage_id TEXT NOT NULL,
        root_kind TEXT NOT NULL CHECK(root_kind IN ('event','effect')),
        occurrence_id TEXT NOT NULL, root_node_id TEXT NOT NULL,
        cause_kind TEXT NOT NULL CHECK(cause_kind IN ('input','timer','execution','instruction','step','external')),
        cause_id TEXT NOT NULL, occurred_at TIMESTAMPTZ NOT NULL, input_json JSONB NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','completed','failed','cancelled')),
        result_json JSONB NOT NULL DEFAULT '{}', finished_at TIMESTAMPTZ, revision BIGINT NOT NULL DEFAULT 1,
        UNIQUE(lineage_id,root_kind,occurrence_id),
        CHECK((status='active')=(finished_at IS NULL)))""")
    connection.execute("CREATE INDEX trigger_paths_lineage_idx ON trigger_paths(lineage_id,occurred_at DESC,trigger_path_id)")
    connection.execute("""CREATE TABLE trigger_path_work (
        trigger_path_id TEXT PRIMARY KEY REFERENCES trigger_paths(trigger_path_id),
        lineage_id TEXT NOT NULL, checkpoint_json JSONB NOT NULL)""")
    connection.execute("""CREATE TABLE trigger_path_steps (
        step_id TEXT PRIMARY KEY, trigger_path_id TEXT NOT NULL REFERENCES trigger_paths(trigger_path_id),
        node_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('event','operator','effect','resident')),
        activation_key TEXT NOT NULL, input_message_id TEXT,
        status TEXT NOT NULL CHECK(status IN ('pending','running','waiting','completed','failed','cancelled','skipped')),
        created_at TIMESTAMPTZ NOT NULL, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
        source_step_id TEXT, wire_id TEXT NOT NULL DEFAULT '', result_json JSONB NOT NULL DEFAULT '{}',
        CHECK((status IN ('pending','running','waiting'))=(finished_at IS NULL)),
        CHECK(input_message_id IS NULL OR kind='resident'))""")
    connection.execute("ALTER TABLE trigger_path_steps ALTER COLUMN trigger_path_id SET (n_distinct = -0.61)")
    connection.execute("CREATE INDEX trigger_path_steps_path_idx ON trigger_path_steps(trigger_path_id,created_at,step_id)")
    connection.execute("CREATE INDEX trigger_path_steps_input_idx ON trigger_path_steps(node_id,input_message_id) WHERE kind='resident'")
    for name, definition in READ_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


READ_INDEXES = {
    "trigger_paths_instruction_idx": "ON trigger_paths(lineage_id,cause_id,occurred_at DESC,trigger_path_id) WHERE cause_kind='instruction'",
    "trigger_path_steps_effect_activation_idx": "ON trigger_path_steps(activation_key) WHERE kind='effect'",
}


def work_in(connection, identity):
    row = connection.execute("SELECT checkpoint_json FROM trigger_path_work WHERE trigger_path_id=%s FOR UPDATE",
                             (identity,)).fetchone()
    if row is None:
        return None
    checkpoint = located_record(row["checkpoint_json"])
    # A backfilled work row may already carry a notification. Remember its
    # identity before the delivery owner removes the acknowledged item.
    checkpoint.setdefault("recorded_notifications", list(checkpoint["outbox"]))
    return checkpoint


def save_work_in(connection, identity, checkpoint):
    """Persist a locked checkpoint and commit its final trace together with outstanding notices."""
    checkpoint["revision"] += 1
    done = (checkpoint["dispatch_done"] and not checkpoint["deliveries"]
            and all(s["status"] in STEP_TERMINAL for s in checkpoint["steps"].values()))
    if done:
        status = checkpoint["status"]
        if status not in TERMINAL:
            status = "completed"
        closed = connection.execute(
            "UPDATE trigger_paths SET status=%s,finished_at=%s,revision=%s,result_json=%s "
            "WHERE trigger_path_id=%s AND status='active'",
            (status, checkpoint.get("finished_at") or utc_now_iso_millis(), checkpoint["revision"],
             encode(checkpoint["result"]), identity),
        )
        checkpoint["closed"] = True
        if closed.rowcount and status == "failed":
            checkpoint["outbox"]["failed_path"] = {"kind": "failed_path"}
        if not checkpoint["outbox"]:
            connection.execute("DELETE FROM trigger_path_work WHERE trigger_path_id=%s", (identity,))
            return status
    saved = connection.execute("UPDATE trigger_path_work SET checkpoint_json=%s WHERE trigger_path_id=%s "
                               "RETURNING lineage_id", (encode(checkpoint), identity)).fetchone()
    if checkpoint["outbox"] and _offline_finished_items.get() is None:
        from ..state_store import get_lineage_data_store
        lineage_id = saved["lineage_id"]
        get_lineage_data_store().database.after_commit(
            lambda: defer_until_state_unlock(lambda: failure_notification_port.drain_path(lineage_id, identity))
        )
    return status if done else "active"


def begin(connection, *, lineage_id, root_kind, occurrence_id, root_node_id, cause_kind, cause_id, occurred_at, input):
    identity = path_id(lineage_id, root_kind, occurrence_id)
    if cause_kind not in CAUSE_KINDS or not all((root_node_id, cause_id, occurred_at)):
        raise ValueError("A trigger occurrence requires its explicit origin and timestamp")
    values = (identity, lineage_id, root_kind, occurrence_id, root_node_id, cause_kind, cause_id,
              instant(occurred_at), encode(input))
    inserted = connection.execute(
        "INSERT INTO trigger_paths(trigger_path_id,lineage_id,root_kind,occurrence_id,root_node_id,"
        "cause_kind,cause_id,occurred_at,input_json,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'active') "
        "ON CONFLICT DO NOTHING RETURNING trigger_path_id", values,
    ).fetchone()
    if inserted:
        work = {"steps": {}, "deliveries": {}, "revision": 1, "dispatch_done": root_kind == "effect",
                "result": {}, "status": "completed", "finished_at": None, "outbox": {}}
        connection.execute("INSERT INTO trigger_path_work(trigger_path_id,lineage_id,checkpoint_json) VALUES(%s,%s,%s)",
                           (identity, lineage_id, encode(work)))
        return identity
    row = connection.execute("SELECT * FROM trigger_paths WHERE lineage_id=%s AND root_kind=%s AND occurrence_id=%s",
                             (lineage_id, root_kind, occurrence_id)).fetchone()
    if row is None:
        raise ValueError(f"Conflicting Trigger Path hash: {identity}")
    changed = [key for key, expected in zip(("root_node_id", "cause_kind", "cause_id", "occurred_at"), values[4:8])
               if row[key] != expected]
    if located_record(row["input_json"]) != located_record(json.loads(values[8])):
        changed.append("input_json")
    if changed:
        raise ValueError(f"Conflicting delivery of an existing trigger occurrence: {', '.join(changed)}")
    return row["trigger_path_id"]


def admit_step(connection, *, trigger_path_id, node_id, kind, activation_key, created_at, input_message_id=None,
               checkpoint=None, predecessors=()):
    if kind == "event":
        raise ValueError("The event is recorded on its Trigger Path")
    identity = step_id(trigger_path_id, kind, node_id, activation_key)
    work = work_in(connection, trigger_path_id)
    existing = connection.execute("SELECT trigger_path_id,kind,node_id,activation_key,input_message_id "
                                  "FROM trigger_path_steps WHERE step_id=%s", (identity,)).fetchone()
    if existing:
        if tuple(existing[k] for k in ("trigger_path_id", "kind", "node_id", "activation_key", "input_message_id")) != (
                trigger_path_id, kind, node_id, activation_key, input_message_id):
            raise ValueError(f"Conflicting Trigger Path step identity: {identity}")
        return identity
    if work is None or work.get("closed"):
        raise ValueError("A terminal Trigger Path cannot accept new work")
    parents = list(predecessors)
    if len(parents) > 1:
        raise ValueError("A Trigger Path step has at most one predecessor")
    source, wire = parents[0] if parents else (None, "")
    if source:
        predecessor = connection.execute("SELECT kind FROM trigger_path_steps WHERE trigger_path_id=%s AND step_id=%s",
                                         (trigger_path_id, source)).fetchone()
        if not predecessor or predecessor["kind"] == "resident":
            raise ValueError("Graph propagation must originate in this path and stops at a Resident")
    connection.execute(
        "INSERT INTO trigger_path_steps(step_id,trigger_path_id,node_id,kind,activation_key,input_message_id,"
        "status,created_at,source_step_id,wire_id) VALUES(%s,%s,%s,%s,%s,%s,'pending',%s,%s,%s)",
        (identity, trigger_path_id, node_id, kind, activation_key, input_message_id, created_at, source or None, wire),
    )
    work["steps"][identity] = dict(step_id=identity, node_id=node_id, kind=kind, activation_key=activation_key,
                                   status="pending", input_message_id=input_message_id, checkpoint=checkpoint or {},
                                   created_at=iso_time(instant(created_at)), source_step_id=source or None, wire_id=wire)
    save_work_in(connection, trigger_path_id, work)
    return identity


def transition_step(connection, identity, *, status, at, checkpoint=None, result=None):
    if status not in STEP_TERMINAL | {"pending", "running", "waiting"} or not at:
        raise ValueError("Invalid step transition")
    row = connection.execute("SELECT trigger_path_id FROM trigger_path_steps WHERE step_id=%s", (identity,)).fetchone()
    if not row:
        raise KeyError(identity)
    path_id = row["trigger_path_id"]
    work = work_in(connection, path_id)
    step = (work or {}).get("steps", {}).get(identity)
    if not step or step["status"] in STEP_TERMINAL:
        previous = connection.execute("SELECT status FROM trigger_path_steps WHERE step_id=%s", (identity,)).fetchone()
        if previous["status"] == status:
            return
        raise ValueError("A terminal step cannot be reopened")
    if step["kind"] == "resident" and result and set(result) - {"disposition"}:
        raise ValueError("Resident output belongs to Agent execution history")
    if status == step["status"] and (result is None or encode(result) == encode(step.get("result"))):
        if checkpoint is not None and encode(checkpoint) != encode(step.get("checkpoint")):
            step["checkpoint"] = dict(checkpoint)
            save_work_in(connection, path_id, work)
        return
    terminal = status in STEP_TERMINAL
    at = iso_time(instant(at))
    step["status"] = status
    if status == "running":
        step.setdefault("started_at", at)
    if checkpoint is not None:
        step["checkpoint"] = dict(checkpoint)
    if result is not None:
        step["result"] = dict(result)
    connection.execute(
        "UPDATE trigger_path_steps SET status=%s,started_at=coalesce(started_at,%s),finished_at=%s,"
        "result_json=coalesce(%s::jsonb,result_json) WHERE step_id=%s",
        (status, at if status == "running" else None, at if terminal else None,
         encode(result) if result is not None else None, identity),
    )
    if terminal:
        step["finished_at"] = at
        if not work.get("finished_at") or instant(work["finished_at"]) < instant(at):
            work["finished_at"] = at
        if status == "failed" or (status == "cancelled" and work["status"] != "failed"):
            work["status"] = status
        if step["kind"] == "resident":
            lineage = connection.execute("SELECT lineage_id FROM trigger_path_work WHERE trigger_path_id=%s",
                                         (path_id,)).fetchone()
            residents = (s for s in work["steps"].values() if s["kind"] == "resident")
            finished_items_in = _offline_finished_items.get() or failure_notification_port.finished_items_in
            items = finished_items_in(connection, lineage["lineage_id"], path_id, residents, at)
            recorded = work["recorded_notifications"]
            for key, item in items.items():
                if key not in recorded:
                    work["outbox"].setdefault(key, item)
                    recorded.append(key)
        else:
            del work["steps"][identity]
    save_work_in(connection, path_id, work)


def cancel(connection, identity, *, at):
    work = work_in(connection, identity)
    if work is None or work.get("closed"):
        return
    for delivery in work["deliveries"].values():
        key = delivery["step_id"]
        admit_step(connection, trigger_path_id=identity, node_id=delivery["wire_id"], kind="operator",
                   activation_key=str(delivery["cursor"]), created_at=delivery["queued_at"],
                   predecessors=[("", delivery["wire_id"])])
        transition_step(connection, key, status="cancelled", at=at,
                        result={"error": "Lineage cancelled before delivery"})
    if work["deliveries"]:
        work = work_in(connection, identity)
    for step in work["steps"].values():
        if step["status"] not in STEP_TERMINAL:
            connection.execute("UPDATE trigger_path_steps SET status='cancelled',finished_at=%s WHERE step_id=%s",
                               (at, step["step_id"]))
            step.update(status="cancelled", finished_at=iso_time(instant(at)))
    work.update(deliveries={}, dispatch_done=True, status="cancelled", finished_at=iso_time(instant(at)))
    save_work_in(connection, identity, work)


def read(connection, identity):
    row = connection.execute("SELECT p.*,w.checkpoint_json FROM trigger_paths p LEFT JOIN trigger_path_work w "
                             "USING(trigger_path_id) WHERE p.trigger_path_id=%s", (identity,)).fetchone()
    if not row:
        return None
    path = decode_times(row, ("occurred_at", "finished_at"))
    work = located_record(path.pop("checkpoint_json") or {})
    path["input"] = located_record(path.pop("input_json"))
    path["result"] = located_record(path.pop("result_json"))
    if path["status"] == "active":
        path["result"] = work["result"]
        path["revision"] = work["revision"]
    path["deliveries"] = list(work.get("deliveries", {}).values())
    path["steps"] = []
    path["edges"] = []
    for row in connection.execute("SELECT * FROM trigger_path_steps WHERE trigger_path_id=%s ORDER BY created_at,step_id",
                                  (identity,)).fetchall():
        step = decode_times(row, ("created_at", "started_at", "finished_at"))
        step["result"] = located_record(step.pop("result_json"))
        step["checkpoint"] = work.get("steps", {}).get(step["step_id"], {}).get("checkpoint", {})
        path["steps"].append(step)
        if step["source_step_id"]:
            path["edges"].append({"source_step_id": step["source_step_id"], "target_step_id": step["step_id"],
                                  "wire_id": step["wire_id"]})
    return path
