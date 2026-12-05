"""The per-input recovery task owns retry policy, attempts and account history."""
from .. import background_tasks as tasks
from ..state_store import get_lineage_data_store


def entries(record, message_id=None):
    rid = record["resident_id"]
    with get_lineage_data_store().database.read() as c:
        rows = c.execute(f"""SELECT DISTINCT ON (payload->'key'->>1) payload,progress
            FROM {tasks.table()} WHERE kind=%s AND subject=%s AND (%s::text IS NULL OR payload->'key'->>1=%s)
            ORDER BY payload->'key'->>1,created_at DESC,task_id DESC""", (tasks.RECOVERY, rid, message_id, message_id)).fetchall()
    return {row["payload"]["key"][1]: dict(row["progress"]) for row in rows}


def ensure(c, rid, mid):
    key = [rid, mid]
    task = tasks.current(c, tasks.RECOVERY, key, writing=True)
    if task:
        return task["task_id"]
    prior = c.execute(f"""SELECT progress FROM {tasks.table()} WHERE kind=%s AND subject=%s
        AND payload->'key'->>1=%s ORDER BY created_at DESC,task_id DESC LIMIT 1""",
                      (tasks.RECOVERY, rid, mid)).fetchone()
    task_id = tasks.admit(c, tasks.RECOVERY, key, {})
    if prior and prior["progress"]:
        tasks.store.record(c, tasks.RECOVERY, task_id, merge={"progress": prior["progress"]})
    return task_id


def update(record, mid, values, *, remove=()):
    with get_lineage_data_store().database.transaction() as c:
        task_id = ensure(c, record["resident_id"], mid)
        tasks.store.record(c, tasks.RECOVERY, task_id, merge={"progress": values},
                           remove={"progress": [[key] for key in remove]} if remove else None)


def run(task_id, payload):
    from . import record_domain, work_recovery
    from .conversation_stream import get_repository
    from .execution_work import read_control

    rid, mid = payload["key"]
    record = record_domain.find_resident(rid)
    if not record:
        return
    states = get_repository().input_statuses_by_id([(rid, mid)])
    state = states.get((rid, mid), {}).get("state")
    entry = entries(record, mid).get(mid, {})
    if entry.get("disabled") or state in {None, "cancelled", "completed"}:
        return
    if state != "failed" and not entry.get("provider_update"):
        return
    work_recovery._reconcile_failed_work([record], {"network": {}, "jobs": {rid: read_control(rid)["state"]},
                                                   "message_id": mid})
    if get_repository().input_statuses_by_id([(rid, mid)]).get((rid, mid), {}).get("state") == "failed":
        from management_portal.execution.providers.failures import failure_code, is_egress_block_failure, is_network_failure
        error = get_repository().input_state(rid, mid).get("error") or {}
        if (is_network_failure(error) or is_egress_block_failure(error) or failure_code(error) in {"network", "timeout"}
                or entry.get("pending_restart") or entry.get("provider_update")):
            if int(entry.get("attempts") or 0) < work_recovery.MAX_RECOVERY_ATTEMPTS or entry.get("provider_update"):
                return work_recovery.RECHECK_SECONDS
    if entries(record, mid).get(mid, {}).get("provider_update"):
        return work_recovery.RECHECK_SECONDS
