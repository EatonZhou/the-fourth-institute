"""Retain the accepted input and retry its quota gate against account observations."""
import time

from management_portal.execution.accounts.quota import model_quota_recovered
from management_portal.execution.quota_reset_time import reset_epoch_seconds

from .. import background_tasks as tasks
from ..domain_ports import execution_port
from ..state_store import get_lineage_data_store
from . import backend, conversation_stream, execution_work, held_infos, input_checkpoints, input_queue_domain
from . import record_domain
from .execution_storage import queue_input
from .quota_account_routes import _resident_quota_account_resolver, _observed_intake


def defer(record, job, now):
    rid, mid = record["resident_id"], job["user_message_id"]
    db = get_lineage_data_store().database
    item = queue_input(job)
    item["retry_of_execution_id"] = job["execution_id"]
    repo = conversation_stream.get_repository()
    with db.transaction() as c:
        root = c.execute("SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s FOR UPDATE",
                         (rid, mid)).fetchone()
        if not root or root["state"] not in {"queued", "running"}:
            return False
        if record.get("intake_open") is not False or str(record.get("intake_transition_id")).startswith("quota:"):
            input_queue_domain.commit_resident_intake_state(record, "closed", rejection=True)
        for member in [item, *(item.get("mailbox_members") or [])]:
            repo.set_input_state(rid, member["user_message_id"], "queued", updated_at=now, error={})
        checkpoint = next((row for row in input_checkpoints.checkpoints(record)
                           if row.get("execution_id") == job["execution_id"] and row.get("message_id") == mid), {})
        infos = checkpoint.get("infos") or []
        if infos:
            from .input_recovery import _validate_recovery_infos
            infos = _validate_recovery_infos(record, checkpoint, job)
        for info in infos:
            repo.reopen_input(rid, info["message_id"])
        if infos:
            held_infos.restore(record, infos)
        execution_work.write(record, {"queue": [item, *execution_work.normalized_queue(job)], "intake_state": "closed"})
        tasks.store.enqueue(c, kind=tasks.QUOTA_REJECTION, task_id=job["execution_id"], subject=rid,
                            payload={"resident_id": rid, "message_id": mid, "transition": record.get("intake_transition_id"),
                                     "rejected_at": now, "provider": backend.execution_provider(record),
                                     "route": backend.execution_account_route(record, backend.session_record(record)) or ""})
    return True


def wake_on_observation(database, record):
    """Reconsider a closed input on a new sample, including after a task deadline."""
    from uuid import uuid4
    rid = record["resident_id"]
    transition = record["intake_transition_id"]
    def wake(c):
        tasks.lock(c, tasks.QUOTA_REJECTION, (rid, transition))
        row = c.execute(f"""SELECT task_id,state,payload FROM {tasks.table()}
            WHERE kind=%s AND subject=%s AND payload->>'transition'=%s
            ORDER BY created_at DESC,task_id DESC LIMIT 1 FOR UPDATE""",
                        (tasks.QUOTA_REJECTION, rid, transition)).fetchone()
        if row and row["state"] == "queued":
            tasks.store.record(c, tasks.QUOTA_REJECTION, row["task_id"],
                               values={"next_attempt_at": tasks.store.WAKE}, touch=False)
        elif row and row["state"] == "failed":
            tasks.store.enqueue(c, kind=tasks.QUOTA_REJECTION, task_id=uuid4().hex,
                                subject=rid, payload=row["payload"])
    database.write(wake)


def failed_checkpoints(record):
    """Return checkpointed inputs whose current failure is a usage limit."""
    from management_portal.execution.providers.failures import is_usage_limit_failure
    from . import recovery_status

    rid = record["resident_id"]
    checkpoints = [entry["message_id"] for entry in input_checkpoints.checkpoints(record)
                   if entry.get("message_id") and isinstance(entry.get("item"), dict)]
    if not checkpoints:
        return []
    states = conversation_stream.get_repository().input_statuses_by_id([(rid, mid) for mid in checkpoints])
    result = []
    for mid in checkpoints:
        state = states.get((rid, mid), {})
        if state.get("state") != "failed" or not is_usage_limit_failure(state.get("error") or {}):
            continue
        recovery = recovery_status.recovery_entry(record, mid)
        if not recovery.get("disabled") and int(recovery.get("attempts") or 0) < recovery_status.MAX_RECOVERY_ATTEMPTS:
            result.append(mid)
    return result


def queue_failed_inputs(record, message_ids):
    """Use the normal requeue owner while intake is still closed."""
    import logging
    from ..domain_ports import resident_domain_port
    from .mailbox import MailboxConflict

    rid = record["resident_id"]
    # Requeue prepends each restored item, so visit newest to oldest.
    for mid in reversed(message_ids):
        try:
            resident_domain_port.requeue(rid, rid, mid, portal_reason="quota_switch", automatic=True)
        except (MailboxConflict, KeyError) as error:
            logging.getLogger(__name__).info("Quota recovery skipped %s/%s: %s", rid, mid, error)


def recheck_after_switch(record):
    """Use the original rejection evidence before the new route is reported to the caller."""
    with get_lineage_data_store().database.read() as c:
        row = c.execute(f"""SELECT payload FROM {tasks.table()}
            WHERE kind=%s AND subject=%s AND payload->>'transition'=%s
            ORDER BY created_at DESC,task_id DESC LIMIT 1""",
                        (tasks.QUOTA_REJECTION, record["resident_id"], record["intake_transition_id"])).fetchone()
    if row:
        _recover(row["payload"], release_only=True)


def recover(task_id, payload):
    return _recover(payload, release_only=False)


def _recover(payload, *, release_only):
    from ..domain_ports import resident_domain_port
    from ..lifecycle import wake_execution_binding
    from . import catalog

    rid = payload["resident_id"]
    current = record_domain.find_resident(rid)
    if not current or current.get("intake_transition_id") != payload["transition"]:
        return
    if not str(payload["transition"]).startswith("quota:rejected:"):
        return
    accounts = execution_port.service().accounts()["accounts"]
    binding = backend.session_record(current)
    resolve = _resident_quota_account_resolver(accounts)
    account_id = resolve(current, binding)
    account = next((row for row in accounts if row["account_id"] == account_id), {})
    quota = account.get("quota_reserve") or {}
    now = time.time()
    rejected = reset_epoch_seconds(payload["rejected_at"])
    resets = [reset_epoch_seconds(window.get("resets_at")) for window in quota.get("windows") or []]
    resets.append(reset_epoch_seconds(quota.get("valid_until")))
    observed = reset_epoch_seconds(quota.get("observed_at"))
    route_changed = (account and (payload["provider"], payload["route"]) !=
                     (account["provider"], account.get("backend_route_id") or "") and payload["route"])
    model = (current.get("execution_settings") or {}).get("model")
    if account and _observed_intake(account, now) == "open" and (
            route_changed or model_quota_recovered(account, model, rejected_at=rejected, now=now) or
            (observed and rejected and observed > rejected and quota.get("fresh")) or
            any(value and rejected and rejected < value <= now for value in resets)):
        with record_domain.state_lock(rid):
            record = record_domain.find_resident(rid)
            if not record or record.get("intake_transition_id") != payload["transition"]:
                return
            latest_binding = backend.session_record(record)
            if (latest_binding != binding or resolve(record, latest_binding) != account_id
                    or (record.get("execution_settings") or {}).get("model") != model):
                return 1  # Retry the still-owned rejection against the new route.
            input_queue_domain.commit_resident_intake_state(record, "open")
        wake_execution_binding(rid)
        return
    if release_only:
        return
    from .intake_reason import should_switch_closed_account
    if account and should_switch_closed_account(current):
        if resident_domain_port.migrate_quota_closed_account(catalog.get_catalog(), current, current["execution_settings"], account, accounts):
            return 5
    if (current.get("family") or {}).get("role") == "steward":
        from .work_recovery import _notify_steward_blocked
        _notify_steward_blocked(current, payload["message_id"], "执行账号额度已用尽")
    future = [value for value in resets if value and value > now]
    return max(1, min(future) - now) if future else 60
