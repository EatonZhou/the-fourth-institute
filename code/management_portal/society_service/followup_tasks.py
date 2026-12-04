"""Post-commit Society operations, dispatched using only the durable task identity."""
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging

from management_portal.resources import business_tasks
from . import invariant_locks
from .state_store import get_lineage_data_store

KIND = "society.followup"
_notice_task = ContextVar("society_notice_task", default=None)
branch_attachment = ContextVar("branch_attachment", default=None)


def task_key(operation, identity):
    return hashlib.sha256(json.dumps([operation, identity], ensure_ascii=True).encode()).hexdigest()


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS society_followups (
        task_id text PRIMARY KEY, operation text NOT NULL, facts jsonb NOT NULL, failure text)""")


def stage(c, operation, identity, **facts):
    key = task_key(operation, identity)
    if business_tasks.enqueue(c, kind=KIND, task_id=key, payload={}, deadline_at=datetime.now(timezone.utc) + timedelta(days=7)):
        c.execute("INSERT INTO society_followups(task_id,operation,facts) VALUES (%s,%s,%s::jsonb)",
                  (key, operation, json.dumps(facts)))
    return key


def wake(task_id):
    """Offer the committed row to the local owner before slower scanner discovery."""
    def notify():
        try:
            consume(task_id)
        except Exception:
            logging.getLogger(__name__).exception("Society follow-up remains pending: %s", task_id)
    get_lineage_data_store().database.after_commit(lambda: invariant_locks.defer_until_state_unlock(notify))


def send_notice_once(recipient, sender, message_id, send):
    """Fence an external delivery. A lost acknowledgement requires evidence at that recipient."""
    task_id = _notice_task.get()
    if task_id is None:
        return send()
    from .resident.conversation_stream import get_repository
    db = get_lineage_data_store().database
    claimed = db.write(lambda c: c.execute(
        "UPDATE society_followups SET facts=facts || jsonb_build_object('notice_recipient',%s::text,"
        "'notice_id',%s::text) WHERE task_id=%s AND NOT (facts ? 'notice_recipient') AND failure IS NULL",
        (recipient, message_id, task_id)).rowcount)
    if not claimed:
        with db.read() as c:
            row = c.execute("SELECT facts FROM society_followups WHERE task_id=%s", (task_id,)).fetchone()
        if row and (row["facts"].get("notice_recipient"), row["facts"].get("notice_id")) == (recipient, message_id):
            msg = get_repository().message(recipient, message_id)
            if msg and msg.get("author_id") == sender:
                return None
        raise RuntimeError("Steward notice delivery awaits its original receipt")
    token = _notice_task.set(None)
    try:
        return send()
    except Exception as exc:
        if getattr(exc, "commit_state", None) == "not_committed":
            db.write(lambda c: c.execute(
                "UPDATE society_followups SET facts=facts-'notice_recipient'-'notice_id' WHERE task_id=%s", (task_id,)))
        raise
    finally:
        _notice_task.reset(token)


def _apply(key, operation, facts):
    from .lineage import aggregate, lifecycle
    from .resident import record_domain
    if operation == "tombstone":
        lid = facts["lineage_id"]
        with aggregate.lineage_scope(lid):
            intent = aggregate.lineage_deletion_intent(lid)
            if intent.get("operation_id") == facts["operation_id"] and intent.get("phase") == "committed":
                lifecycle._sync_deleted_lineage_resource_identity(intent["definition"], intent["deleted_by"], intent["deleted_at"])
                get_lineage_data_store().lineage_deletion_operations.delete(lid)
    elif operation == "branch_attachment":
        # The creator owns the same edge lease through graph attachment.
        lid, rid = facts["lineage_id"], facts["resident_id"]
        with invariant_locks.resident_lifecycle_lock(f"fork-attach:{lid}:{facts['edge_id']}") as owned:
            if not owned:
                return 5
            db = get_lineage_data_store().database
            with db.transaction() as c:
                if not c.execute("SELECT 1 FROM society_followups WHERE task_id=%s FOR UPDATE", (key,)).fetchone():
                    return
                record_domain.lifecycle_operations().enqueue_cleanup(rid, [{
                    "kind": "discard_unattached_branch", "lineage_id": lid, "resident_id": rid, "actor": facts["actor"],
                    "edge_id": facts["edge_id"], "source": facts["source"],
                }])
                c.execute("DELETE FROM society_followups WHERE task_id=%s", (key,))
    elif operation == "workflow":
        from . import system_workflow_switches
        system_workflow_switches.sync_lineage(facts["lineage_id"], known_keys=tuple(facts["known_keys"]))
    elif operation == "membership":
        lid = facts["lineage_id"]
        with aggregate.lineage_scope(lid):
            try:
                current = aggregate.read_lineage_state(lid)
            except KeyError:
                return
            added = set(facts["residents"])
            nodes = [node for node in current.get("nodes", []) if node["id"] in added]
            record_domain.sync_lineage_member_credentials({**current, "nodes": nodes})
    elif operation == "retitle":
        from .family.steward_notifications import announce_member_retitle
        announce_member_retitle(**facts, message_id="msg_" + key[:32])
    elif operation == "moved":
        from .templates.familize import member_moved_out
        from .family import storage
        with get_lineage_data_store().database.read() as c:
            roles = storage.roles_of(c, facts["block"]["id"])
        if all(facts["block"]["family"][role] in roles[role] for role in ("facade", "steward")):
            member_moved_out(**facts, message_id="msg_" + key[:32])
    elif operation == "facade":
        from .family import direct_delivery
        return direct_delivery.reconcile(**facts)
    elif operation == "relay":
        from .family.relay_protocol import _complete_relay
        from .resident.conversation_stream import get_repository
        repo = get_repository()
        member = (facts["member_id"], facts["member_message_id"])
        source = tuple(facts["source"])
        from .family.relay_marks import relay_mark
        if repo.message_business_ref(*member) == relay_mark(*source):
            _complete_relay(source, *member)
    else:
        raise ValueError("Unknown Society follow-up operation")


def consume(task_id, failure=None):
    db = get_lineage_data_store().database
    with invariant_locks.resident_lifecycle_lock("society-followup-" + task_id) as owned:
        if not owned:
            raise RuntimeError("Follow-up is already running")
        with db.read() as c:
            row = c.execute("SELECT operation,facts FROM society_followups WHERE task_id=%s AND failure IS NULL",
                            (task_id,)).fetchone()
        if row is None:
            return
        if failure:
            db.write(lambda c: c.execute("UPDATE society_followups SET failure=%s WHERE task_id=%s AND failure IS NULL",
                                         (failure, task_id)))
        else:
            op, facts = row["operation"], row["facts"]
            notice = op in {"retitle", "moved"} or (op == "facade" and facts.get("info"))
            token = _notice_task.set(task_id if notice else None)
            try:
                delay = _apply(task_id, op, {k: v for k, v in facts.items() if k not in {"notice_recipient", "notice_id"}})
            finally:
                _notice_task.reset(token)
            if delay is None:
                db.write(lambda c: c.execute("DELETE FROM society_followups WHERE task_id=%s", (task_id,)))
            return delay


def _rpc(params):
    from management_common.society_rpc_client import request_society, society_service_socket
    return request_society(society_service_socket(), "runtime.followup.consume", params, timeout=120, restart_wait=0)


def run(task_id, payload):
    return _rpc({"task_id": task_id})["delay"]


def expired(task_id, payload, reason):
    _rpc({"task_id": task_id, "expiry_reason": reason})


def register():
    business_tasks.register(KIND, run, expired)
