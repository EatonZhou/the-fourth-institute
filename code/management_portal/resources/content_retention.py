"""Release turn receipts after the terminal execution's card has been accounted for."""

from management_common.terminal_status import TERMINAL_STATUSES
from .content_change_storage import table


def acknowledge(store, execution_id, actor, change_ids, message_id, probe):
    if (
        not message_id
        or not isinstance(change_ids, list)
        or any(not isinstance(i, str) or not i for i in change_ids)
    ):
        raise ValueError("Invalid resource card confirmation")
    facts = probe(execution_id)
    if facts.get("agent_id") != actor or facts.get("status") not in TERMINAL_STATUSES:
        raise ValueError("Execution is not terminal for this actor")
    with store.database.transaction() as c:
        if c.execute(
            f"SELECT 1 FROM {table()} WHERE change_id=ANY(%s) AND (execution_id,actor)<>(%s,%s) LIMIT 1",
            (change_ids, execution_id, actor),
        ).fetchone():
            raise ValueError("Card confirmation differs from receipt ownership")
        removed = c.execute(
            f"DELETE FROM {table()} WHERE execution_id=%s AND actor=%s",
            (execution_id, actor),
        ).rowcount
    return {"confirmed": removed, "protected_legacy": 0}


def settle_terminal(store, task_id, lease_owner, attempt):
    """Release only the receipts belonging to an expiring or cancelled confirmation."""
    from management_common.tasks.schema import schema

    with store.database.transaction() as conn:
        job = conn.execute(
            f"""SELECT subject,payload FROM {schema()}.tasks
            WHERE kind='society.resident_terminal' AND task_id=%s AND owner_service='SocietyService'
            AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp()
            AND (state='expiring' OR (state='running' AND cancel_requested_at IS NOT NULL))
            FOR UPDATE""",
            (task_id, lease_owner, attempt),
        ).fetchone()
        if job is None:
            raise ValueError("Terminal confirmation lease expired or changed")
        data = job["payload"]
        if (
            data.get("observer") != "resource_changes"
            or not data.get("execution_id")
            or not job["subject"]
            or job["subject"] != data.get("fact", {}).get("resident_id")
        ):
            raise ValueError("Task does not own Resource confirmation")
        removed = conn.execute(
            f"DELETE FROM {table()} WHERE execution_id=%s AND actor=%s",
            (data["execution_id"], job["subject"]),
        ).rowcount
    return {"released": removed}
