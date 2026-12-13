"""Post-commit Society operations, dispatched using only the durable task identity."""
from .domain_ports import followup_port
from contextvars import ContextVar
from . import publication_tasks as tasks
import hashlib
import json
import logging

from .state_store import get_lineage_data_store

KIND = "society.followup"
_notice_task = ContextVar("society_notice_task", default=None)
branch_attachment = ContextVar("branch_attachment", default=None)


def task_key(operation, identity):
    return hashlib.sha256(json.dumps([operation, identity], ensure_ascii=True).encode()).hexdigest()


def stage(c, operation, identity, **facts):
    key = task_key(operation, identity)
    subject = facts.get("resident_id") or facts.get("member_id") or facts.get("lineage_id") or ""
    tasks.stage(c, KIND, key, {"operation": operation, "facts": facts}, subject, facts.get("actor", ""))
    return key


def wake(task_id):
    def attempt():
        try:
            tasks.run_inline(KIND, task_id, followup_port.run)
        except Exception as exc:
            logging.getLogger(__name__).warning("Society follow-up %s deferred (%s)", task_id, type(exc).__name__)
    tasks.after_commit(attempt)


def settle_attachment(c, resident_id):
    # Both the attachment and its compensation hold the same edge lock. The
    # receipt commits with the effective action, including on crash and replay.
    tasks.store.record(c, KIND, task_key("branch_attachment", resident_id), match=tasks.store.Match(states=tasks.store.OPEN_STATES),
                       merge={"result_ref": {"settled": True}}, touch=False)


def send_notice_once(recipient, sender, message_id, send):
    """Fence an external delivery. A lost acknowledgement requires evidence at that recipient."""
    task_id = _notice_task.get()
    if task_id is None:
        return send()
    from .resident.conversation_stream import get_repository
    db = get_lineage_data_store().database
    claimed = db.write(lambda c: tasks.store.record(
        c, KIND, task_id, match=tasks.store.Match(states=("running",), missing=("result_ref", "notice_recipient")),
        merge={"result_ref": {"notice_recipient": recipient, "notice_id": message_id}}, touch=False))
    if not claimed:
        with db.read() as c:
            row = tasks.store.read_task(c, KIND, task_id)
        if row and (row["result_ref"].get("notice_recipient"), row["result_ref"].get("notice_id")) == (recipient, message_id):
            msg = get_repository().message(recipient, message_id)
            if msg and msg.get("author_id") == sender:
                return None
        raise RuntimeError("Steward notice delivery awaits its original receipt")
    token = _notice_task.set(None)
    try:
        return send()
    except Exception as exc:
        if getattr(exc, "commit_state", None) == "not_committed":
            db.write(lambda c: tasks.store.record(c, KIND, task_id, remove={"result_ref": [("notice_recipient",), ("notice_id",)]}, touch=False))
        raise
    finally:
        _notice_task.reset(token)
