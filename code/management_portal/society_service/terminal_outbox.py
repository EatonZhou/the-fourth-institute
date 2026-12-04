"""Transactional, individually acknowledged deliveries of Resident terminal facts."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from management_portal.resources import business_tasks
from .family.relay_reference import MAX_RELAY_HOPS
from .lineage.data_definitions import terminal_observers
from .runtime.contracts import ResidentTerminalFact

KIND = "society.resident_terminal"
EVENTS = {"completed": "resident.work_finished", "failed": "resident.work_failed",
          "cancelled": "resident.work_cancelled"}


def install(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS resident_terminal_outbox (
        task_id text PRIMARY KEY, fact jsonb NOT NULL, last_error text, failure text)""")


def _task_id(execution_id, observer, target):
    identity = json.dumps([execution_id, observer, target], sort_keys=True)
    return hashlib.sha256(identity.encode()).hexdigest()


def _put(connection, execution_id, observer, fact, **target):
    task_id = _task_id(execution_id, observer, target)
    payload = dict(execution_id=execution_id, observer=observer, fact=fact, **target)
    if business_tasks.enqueue(connection, kind=KIND, task_id=task_id, payload={},
                              deadline_at=datetime.now(timezone.utc) + timedelta(days=7)):
        connection.execute("INSERT INTO resident_terminal_outbox(task_id,fact) VALUES (%s,%s::jsonb)",
                           (task_id, json.dumps(payload)))


def enqueue_confirmation(connection, resident_id, execution_id):
    _put(connection, execution_id, "resource_changes", {"resident_id": resident_id})


def _subjects(connection, resident_id, message_id):
    rows = connection.execute("""
        WITH RECURSIVE subjects(rid,mid,depth) AS (
            SELECT %s::text,%s::text,0 UNION ALL
            SELECT r.resident_id,r.message_id,s.depth+1 FROM subjects s
            JOIN family_relay_entries r ON r.section='links'
              AND r.value->>'resident_id'=s.rid AND r.value->>'message_id'=s.mid
            WHERE s.depth < %s)
        SELECT DISTINCT rid,mid FROM subjects""", (resident_id, message_id, MAX_RELAY_HOPS))
    return {row["rid"]: row["mid"] for row in rows.fetchall()}


def enqueue_terminal(connection, resident_id, job, status, at):
    eid = job.get("execution_id")
    if not eid:
        return
    enqueue_confirmation(connection, resident_id, eid)
    if not job.get("user_message_id") or job.get("operation") in {"backend_compact", "context_fork_create"}:
        return
    fact = ResidentTerminalFact(resident_id=resident_id, actor=job["actor"], message_id=job["user_message_id"],
                                terminal_status=status, completed_at=at,
                                lineage_id=job.get("lineage_id") or "").to_payload()
    def put(observer, **target):
        _put(connection, eid, observer, fact, **target)
    put("profiles")
    if status == "completed":
        put("summary")
    if status == "failed":
        put("family_failure")
    if job.get("business_ref"):
        put("feature")
    local = {fact["lineage_id"]} if fact.get("lineage_id") else {
        row["lineage_id"] for row in connection.execute(
            "SELECT lineage_id FROM lineage_nodes WHERE node_id=%s AND deleted_at IS NULL",
            (resident_id,)).fetchall()}
    for lid in sorted(local):
        put("lineage", lineage_id=lid)
    subjects = _subjects(connection, resident_id, fact["message_id"])
    targets = set()
    for subject in subjects:
        for lid, sources in terminal_observers(connection, subject, EVENTS[status]).items():
            targets.update((lid, source) for source in sources)
    for lid, source in sorted(targets):
        put("event", lineage_id=lid, source=source, subjects=subjects, local=lid in local)


def _deliver(item):
    from .lineage import domain, program_terminal_reconciliation as terminal
    from .resident import conversation_stream, resource_changes
    from .runtime.backend_adapter import _chatroom_terminal
    f = item["fact"]
    rid = f["resident_id"]
    observer = item["observer"]
    if observer == "resource_changes":
        return resource_changes.reconcile(conversation_stream.get_repository(), rid, item["execution_id"])
    mid, status = f["message_id"], f["terminal_status"]
    if observer == "profiles":
        from .lineage.program_resident_inputs import cleanup_delivery_profiles
        cleanup_delivery_profiles(lineage_id=f.get("lineage_id", ""), message_id=mid)
    elif observer == "summary":
        from .resident_context.work_summary import record_completed_work_round
        record_completed_work_round(rid, mid)
    elif observer == "family_failure":
        from .family.recovery import route_task_failed
        route_task_failed(rid, mid)
    elif observer == "feature":
        ref = conversation_stream.get_repository().message_business_ref(rid, mid)
        _chatroom_terminal(ResidentTerminalFact.from_payload({**f, "business_ref": ref}))
    elif observer == "lineage":
        domain.handle_resident_message_terminal(rid, f["actor"], mid, completed_at=f["completed_at"],
            lineage_id=item["lineage_id"], terminal_status=status, program_event_source_ids=set())
    elif observer == "event":
        from .lineage.instruction_context import automatic_scope
        ports = domain._program_terminal_ports()
        lid = item["lineage_id"]
        with ports.state.lineage_scope(lid):
            try:
                lineage = ports.state.read_lineage_state(lid)
            except KeyError:
                return
            actor = f["actor"] if item["local"] else ports.directory.lineage_runtime_actor(lineage)
            if item["local"] and not ports.directory.actor_can_manage_lineage(lineage, actor):
                return
        subjects = {subject: (message, {} if subject == rid else
                    {"member_resident_id": rid, "member_message_id": mid})
                    for subject, message in item["subjects"].items()}
        options = dict(completed_at=f["completed_at"], event_source_ids={item["source"]},
                       subjects=subjects, ports=ports)
        with automatic_scope(actor):
            if status == "completed":
                terminal.dispatch_program_resident_work_finished(lid, rid, mid, actor, **options)
            else:
                terminal.dispatch_program_resident_terminal_event(lid, rid, mid, actor,
                    event_type=EVENTS[status], **options)
    else:
        raise ValueError(f"Unknown terminal observer {observer}")


def consume(task_id):
    from .state_store import get_lineage_data_store
    db = get_lineage_data_store().database
    with db.read() as connection:
        row = connection.execute("SELECT fact FROM resident_terminal_outbox WHERE task_id=%s "
                                 "AND failure IS NULL", (task_id,)).fetchone()
        if not row:
            return None
        item = row["fact"]
        if item["observer"] in {"event", "lineage"} and item["fact"]["terminal_status"] == "completed":
            # Effects may read summary gaps as soon as a completion is delivered.
            predecessor = _task_id(item["execution_id"], "summary", {})
            if connection.execute("SELECT 1 FROM resident_terminal_outbox WHERE task_id=%s AND failure IS NULL",
                                  (predecessor,)).fetchone():
                return 1
    from .resident.resource_changes import ConfirmationPending
    try:
        delay = _deliver(item)
    except Exception as exc:
        # Arbitrary exception messages can contain caller material. Only this
        # domain exception carries a controlled reason code.
        reason = str(exc) if isinstance(exc, ConfirmationPending) else type(exc).__name__
        db.write(lambda c: c.execute("UPDATE resident_terminal_outbox SET last_error=%s "
                                     "WHERE task_id=%s AND failure IS NULL", (reason, task_id)))
        raise
    if delay is not None:
        return delay
    db.write(lambda c: c.execute("DELETE FROM resident_terminal_outbox WHERE task_id=%s AND failure IS NULL",
                                 (task_id,)))


def run(task_id, payload):
    from management_common.society_rpc_client import request_society, society_service_socket
    return request_society(society_service_socket(), "runtime.terminal.consume", {"task_id": task_id},
                    timeout=360, restart_wait=0)


def on_expired(task_id, payload, reason):
    from management_common.portal.database import portal_database
    db = portal_database(schema="society")
    db.write(lambda c: c.execute("UPDATE resident_terminal_outbox SET failure=%s "
                                 "WHERE task_id=%s AND failure IS NULL", (reason, task_id)))


def register():
    business_tasks.register(KIND, run, on_expired)
