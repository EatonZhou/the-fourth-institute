"""Settle the original execution after its Resident releases the active slot."""

from management_common.terminal_status import TERMINAL_STATUSES
from ..domain_ports import execution_port
from ..state_store import get_lineage_data_store


def run(task_id, payload):
    execution_id = payload["execution_id"]
    actor = payload["actor"]
    with get_lineage_data_store().database.read() as connection:
        if connection.execute(
            "SELECT 1 FROM resident_execution_work WHERE execution_id=%s", (execution_id,)
        ).fetchone():
            return 2
    service = execution_port.service()
    try:
        snapshot = service.status(execution_id, actor=actor, include_events=False, include_result=False)
    except KeyError:
        return
    scheduler = snapshot.get("scheduler") or {}
    if scheduler.get("agent_id") not in {None, payload["resident_id"]}:
        raise ValueError("Released execution belongs to another Resident")
    if snapshot.get("status") in TERMINAL_STATUSES:
        service.acknowledge(execution_id, actor=actor)
        return
    if not scheduler.get("cancel_requested"):
        service.cancel(execution_id, actor=actor, reason="Resident released this Execution")
    return 2
