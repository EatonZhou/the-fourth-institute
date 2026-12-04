from __future__ import annotations

import logging

from management_common.resource.turn_artifacts import content_part, segment_id
from management_portal.resources import get_resource_service


def display_outputs(repository, resident_id: str, execution_id: str) -> list[dict]:
    try:
        source = repository.agent_data.operation_record(segment_id(execution_id, resident_id))
    except KeyError:
        changes = get_resource_service().execution_content_changes(execution_id, actor=resident_id)
        if not changes:
            return []
        part = content_part(changes, execution_id=execution_id, actor=resident_id)
        created_at = changes[-1]["created_at"]
        repository.agent_data.put_operation_record(
            segment_id=part["segment_id"], segment_type="artifact", content=part,
            content_type="application/json", created_at=created_at,
            created_by_agent_id=resident_id, created_by_actor_ref=resident_id,
            performed_by_actor_ref=resident_id, execution_id=execution_id,
        )
    else:
        part, created_at = source["content"], source["created_at"]
    return [{"output_id": "msg_" + part["segment_id"].removeprefix("segment_"),
             "created_at": created_at, "phase": "resource_changes", "content_parts": [part]}]


class ConfirmationPending(RuntimeError):
    """A fixed reason code for missing durable confirmation evidence."""


def confirm_committed(repository, resident_id, execution_id):
    """The public message omits execution_id. Verify the stored Chat row and artifact."""
    identity = segment_id(execution_id, resident_id)
    message_id = "msg_" + identity.removeprefix("segment_")
    message = repository.agent_data.chat_message(resident_id, message_id)
    if not message:
        return "message_missing"
    if message.get("execution_id") != execution_id:
        return "message_execution_mismatch"
    if not any(part.get("type") == "resource_changes" and part.get("segment_id") == identity
               for part in message.get("content_parts") or []):
        return "message_card_missing"
    try:
        source = repository.agent_data.operation_record(identity)
    except KeyError:
        return "artifact_missing"
    part = source["content"]
    if part.get("diff_truncated"):
        return "diff_truncated"
    if part.get("execution_id") != execution_id or part.get("segment_id") != identity:
        raise ValueError("Committed Resource card identity differs")
    get_resource_service().content_changes_committed(execution_id, resident_id, message_id,
        [row["change_id"] for row in part["changes"]])
    return "confirmed"


def reconcile(repository, resident_id, execution_id):
    from management_portal.execution import transaction_facts
    from ..state_store import get_lineage_data_store

    with get_lineage_data_store().database.read() as connection:
        row = connection.execute(f"SELECT status FROM {transaction_facts.execution_facts()} e "
                                 "WHERE execution_id=%s AND agent_id=%s", (execution_id, resident_id)).fetchone()
    if not row:
        raise ValueError("Resident execution identity missing for Resource confirmation")
    if row["status"] not in {"completed", "failed", "cancelled"}:
        return 30
    reason = confirm_committed(repository, resident_id, execution_id)
    if reason == "message_missing" and not get_resource_service().execution_content_changes(
            execution_id, actor=resident_id):
        return
    if reason == "diff_truncated":
        # The snapshot intentionally omits bytes. Keep the original receipts.
        return
    if reason != "confirmed":
        logging.getLogger(__name__).warning("Resource confirmation deferred resident=%s execution=%s reason=%s",
                                           resident_id, execution_id, reason)
        raise ConfirmationPending(reason)


def backfill(*, apply=False):
    """Schedule historical terminal receipts. The default only counts eligible executions."""
    from management_portal.execution import transaction_facts
    from management_portal.resources.content_change_storage import LAYOUT
    from management_portal.resources.content_retention import tables
    from ..state_store import get_lineage_data_store
    from ..terminal_outbox import enqueue_confirmation

    def scan(connection):
        LAYOUT.gate(connection)
        receipts = LAYOUT.address(connection)
        retention, _ = tables()
        rows = connection.execute(f"""SELECT DISTINCT t.execution_id,t.actor FROM {receipts} t
            JOIN {retention} r USING(change_id)
            JOIN {transaction_facts.execution_facts()} e ON e.execution_id=t.execution_id AND e.agent_id=t.actor
            WHERE r.committed_at IS NULL AND e.status IN ('completed','failed','cancelled')
            ORDER BY t.execution_id,t.actor""").fetchall()
        if apply:
            for row in rows:
                enqueue_confirmation(connection, row["actor"], row["execution_id"])
        return len(rows)

    db = get_lineage_data_store().database
    if apply:
        return db.write(scan)
    with db.read() as connection:
        return scan(connection)
