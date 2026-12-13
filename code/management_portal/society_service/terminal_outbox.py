"""Transactional, individually acknowledged deliveries of Resident terminal facts."""
from __future__ import annotations

import hashlib
import json
from . import publication_tasks as tasks

from .family.relay_reference import MAX_RELAY_HOPS
from .lineage.data_definitions import terminal_observers
from .runtime.contracts import ResidentTerminalFact

KIND = "society.resident_terminal"
EVENTS = {"completed": "resident.work_finished", "failed": "resident.work_failed",
          "cancelled": "resident.work_cancelled"}


def _task_id(execution_id, observer, target):
    identity = json.dumps([execution_id, observer, target], sort_keys=True)
    return hashlib.sha256(identity.encode()).hexdigest()


def _put(connection, execution_id, observer, fact, **target):
    task_id = _task_id(execution_id, observer, target)
    payload = dict(execution_id=execution_id, observer=observer, fact=fact, **target)
    tasks.stage(connection, KIND, task_id, payload, fact["resident_id"], fact.get("actor", ""),
                immediate=True)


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
    from .user_pending_question_storage import TABLE as recipients
    connection.execute(f"DELETE FROM {recipients} WHERE source_resident_id=%s AND execution_id=%s", (resident_id, eid))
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
            "SELECT lineage_id FROM lineage_nodes WHERE node_id=%s",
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
