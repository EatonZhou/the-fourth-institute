"""Durable session migrations admitted while the current execution is still running."""
from __future__ import annotations
import copy
import logging
import secrets
from management_common.terminal_status import TERMINAL_STATUSES
from . import catalog as resident_catalog, execution_work as resident_execution_work
from ..domain_ports import resident_domain_port

def pending(record):
    return (record.get("session_restart") or {}).get("deferred") or {}


def waiting_to_clear(record):
    state = record.get("session_restart") or {}
    return state.get("operation") == "clear_context" and bool(pending(record))


def blocks_new_execution(record, job):
    """Let a submitted round settle while fencing any new submission."""
    if resident_execution_work.submitted_execution_id(job):
        return False
    from . import record_domain as resident_record_domain
    return waiting_to_clear(record) or bool(
        record.get("context_reset_at")
        and resident_record_domain.lifecycle_operations().pending(record["resident_id"])
    )


def schedule(record, actor, payload, source, intent, *, model_operation: bool = False, portal_reason=""):
    from . import domain_common as resident_domain_common, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain
    from .session_preservation import request_signature, check_replay
    rid = record["resident_id"]
    with resident_record_domain.state_lock(rid):
        current = copy.deepcopy(resident_record_domain.find_resident(rid))
        previous = pending(current)
        if previous.get("request_id") == payload.get("idempotency_key") and previous:
            check_replay(current["session_restart"], payload)
            return copy.deepcopy(current["session_restart"])
        if previous:
            raise ValueError("已有等待本轮结束的迁移，请先取消原迁移")
        before = "closed" if current.get("intake_open") is False else "open"
        request_id = payload.get("idempotency_key") or "deferred:" + secrets.token_hex(12)
        state = {"status": "accepted", "phase": "waiting_current_execution", "restart_id": "restart_" + secrets.token_hex(12),
                 "request_id": request_id, "resident_id": rid, "submitted_by": actor, "submitted_at": resident_domain_common.now_iso(),
                 "source": {"provider": source["provider"], "account_id": source["account_id"]}, "target": {"provider": intent["target_provider"], "account_id": intent["target_account"]},
                 "requested_strategy": intent["context_strategy"], "intent": intent, "previous_session_retained": True}
        state.update(operation=intent.get("operation", "restart"), operation_id=state["restart_id"],
                     request_signature=request_signature(payload), context_result="pending",
                     model_operation=model_operation)
        if state["operation"] == "clear_context":
            from .pending_session_context import context_operation
            previous_context = context_operation(current)
            if previous_context.get("pending_handoff"):
                state["context_before_clear"] = copy.deepcopy(previous_context)
        if portal_reason:
            state["reason"] = portal_reason
        def commit():
            if before == "open":
                resident_input_queue_domain.commit_resident_intake_state(current, "closed")
            state["deferred"] = {"request_id": request_id, "actor": actor,
                                 "payload": {**payload, "idempotency_key": request_id + ":execute"},
                                 "intake_before": before, "transition_id": current.get("intake_transition_id", ""),
                                 "phase": "waiting"}
            from .. import background_tasks as tasks
            db = resident_catalog.get_catalog().state_store.database
            db.write(lambda c: tasks.store.enqueue(c, kind=tasks.DEFERRED_RESTART, task_id=request_id + ":" + current["resident_id"],
                                                   subject=current["resident_id"],
                                                   payload={"resident_id": current["resident_id"], "request_id": request_id}))
            current["session_restart"] = state
            resident_record_domain.save_resident_record(current)
        resident_catalog.get_catalog().state_store.transaction(commit)
        return copy.deepcopy(state)


def release(record, pending):
    from . import input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain
    def commit():
        from .restart_handoff import restore_preparation
        restore_preparation(record)
        record["session_restart"].pop("deferred", None)
        if pending.get("intake_before") == "open" and pending.get("transition_id") == record.get("intake_transition_id"):
            resident_input_queue_domain.commit_resident_intake_state(record, "open")
        resident_record_domain.save_resident_record(record)
    resident_catalog.get_catalog().state_store.transaction(commit)


def release_finished(record, deferred):
    state = record.get("session_restart") or {}
    if (deferred and state.get("status") in TERMINAL_STATUSES
            and (state.get("execution_request_id") or state.get("request_id")) == deferred["payload"]["idempotency_key"]):
        release(record, deferred)
        return True
    return False


def cancel(record, restart_id):
    deferred = pending(record)
    state = record.get("session_restart") or {}
    if (state.get("status") != "accepted" or not deferred
            or deferred.get("phase") != "waiting" or state.get("restart_id") != restart_id):
        return None
    handoff = deferred.get('handoff')
    if handoff and handoff.get('phase') != 'withdrawn':
        from .restart_handoff import original_input_finished
        if not original_input_finished(record, handoff):
            raise ValueError('排队执行正在交接，请在回执确认后取消迁移')
    state = {**state, "status": "cancelled", "phase": "cancelled", "context_result": "unchanged"}
    record["session_restart"] = state
    release(record, deferred)
    return copy.deepcopy(state)


def advance(record):
    """Continue the original request, retaining its explicit or background origin."""
    from . import record_domain as resident_record_domain
    rid = str(record.get("resident_id") or "")
    if not pending(record):
        return False
    with resident_record_domain.state_lock(rid):
        current = copy.deepcopy(resident_record_domain.find_resident(rid) or {})
        deferred = copy.deepcopy(pending(current))
        if not deferred:
            return False
        state = current.get("session_restart") or {}
        execute_key = deferred["payload"]["idempotency_key"]
        if (state.get("execution_request_id") or state.get("request_id")) == execute_key:
            return not release_finished(current, deferred)
        if state.get("request_id") != deferred.get("request_id"):
            # A newer human migration takes precedence.
            release(current, deferred)
            return False
        job = resident_execution_work.read(current)
        needs_handoff = (resident_execution_work.is_active(job)
                         and not resident_execution_work.can_preserve_for_session_restart(job))
    if needs_handoff:
        from .restart_handoff import advance as handoff_unstarted_input
        if not handoff_unstarted_input(current):
            # A completed Execution can outlive its Society completion waiter.
            # Reattach through the normal recovery path while the restart waits.
            resident_domain_port.resume_resident_execution(rid)
            return False
    try:
        if state.get("operation") == "clear_context":
            return resident_domain_port.apply_deferred_context_clear(rid, deferred["request_id"])
        receipt = resident_domain_port.restart_resident_session(
            rid, deferred["actor"], deferred["payload"], portal_reason=str(state.get("reason") or ""),
        )
    except Exception as exc:
        with resident_record_domain.state_lock(rid):
            current = copy.deepcopy(resident_record_domain.find_resident(rid) or {})
            if pending(current).get("request_id") != deferred["request_id"]:
                return False
            current["session_restart"] = {**(current.get("session_restart") or {}), "status": "failed", "phase": "failed", "error": str(exc)}
            release(current, deferred)
        return False
    with resident_record_domain.state_lock(rid):
        current = copy.deepcopy(resident_record_domain.find_resident(rid) or {})
        if pending(current).get("request_id") == deferred["request_id"]:
            current["session_restart"]["deferred"]["phase"] = "migrating"
            if receipt.get("status") in TERMINAL_STATUSES:
                release(current, deferred)
            else:
                resident_record_domain.save_resident_record(current)
    return receipt.get("status") == "accepted"


def run(task_id, payload):
    from . import record_domain
    record = record_domain.find_resident(payload["resident_id"]) or {}
    if pending(record).get("request_id") == payload["request_id"]:
        advance(record)
        record = record_domain.find_resident(payload["resident_id"]) or {}
        if pending(record).get("request_id") == payload["request_id"]:
            return 5
