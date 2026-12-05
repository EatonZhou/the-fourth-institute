"""Transactional, individually acknowledged deliveries of Resident terminal facts."""
from __future__ import annotations
from management_common.tasks import runtime as task_runtime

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
        options = dict(execution_id=item["execution_id"], completed_at=f["completed_at"], event_source_ids={item["source"]},
                       subjects=subjects, ports=ports)
        with automatic_scope(actor):
            if status == "completed":
                terminal.dispatch_program_resident_work_finished(lid, rid, mid, actor, **options)
            else:
                terminal.dispatch_program_resident_terminal_event(lid, rid, mid, actor,
                    event_type=EVENTS[status], **options)
    else:
        raise ValueError(f"Unknown terminal observer {observer}")


def run(task_id, payload):
    from .state_store import get_lineage_data_store
    if payload["observer"] in {"event", "lineage"} and payload["fact"]["terminal_status"] == "completed":
        predecessor = _task_id(payload["execution_id"], "summary", {})
        with get_lineage_data_store().database.read() as connection:
            if connection.execute(
                f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND task_id=%s AND state IN {tasks.ACTIVE}",
                (KIND, predecessor),
            ).fetchone():
                return 1
    from .graph.paths import MissingTerminalExecution
    from management_common.tasks.attempts import TaskFailure
    try:
        return _deliver(payload)
    except MissingTerminalExecution as exc:
        return TaskFailure(str(exc))


def settle_terminal(task_id, payload, reason=None):
    if payload.get("observer") == "resource_changes":
        from management_common.tasks.store import current_attempt
        from management_portal.resources import get_resource_service
        claim = current_attempt()
        if claim is None or claim["task_id"] != task_id or claim["kind"] != KIND:
            raise RuntimeError("Resource confirmation requires its claimed attempt")
        get_resource_service().settle_terminal_changes(task_id, claim["lease_owner"], claim["attempts"])


def register():
    task_runtime.register(KIND, run, settle_terminal, on_cancel=settle_terminal)
