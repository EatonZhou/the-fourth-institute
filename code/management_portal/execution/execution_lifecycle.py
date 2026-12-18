"""Commit scheduler admission/outcome with the authoritative Agent execution.

The caller supplies its transaction. Qualified Agent tables make the queue
change and execution fact atomic even though their owners use separate schemas.
Worker leases and retry checkpoints remain scheduler state.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from management_common.terminal_status import TERMINAL_STATUSES
from management_common.location_records import located_record
from management_common.portal.database import _database_schema
from management_common.postgres.database import PostgresConnection

from .execution_inputs import lock_agent_trace
from .turn_continuation import ProviderTurnEnded
from .agent_data.execution_facts import put_fact
from .submission_identity import SubmissionIdentity


class _AgentTransaction(PostgresConnection):
    """Borrow the queue transaction without preparing SQL in its other schema."""

    def execute(self, statement, parameters=None):
        return self.raw.execute(statement, tuple(parameters or ()), prepare=False)


@contextmanager
def _agent_transaction(connection: Any):
    prior_path = connection.execute("SELECT current_setting('search_path')").fetchone()[0]
    try:
        with connection.raw.transaction():
            connection.execute("SELECT set_config('search_path',%s,true)", ('"' + _database_schema("agent") + '"',))
            yield _AgentTransaction(connection.raw)
    finally:
        connection.execute("SELECT set_config('search_path',%s,true)", (prior_path,))


def reset_provider_context(connection: Any, agent_id: str, *, reset_at: str, actor_ref: str) -> str:
    """Write the context boundary in the same transaction as the accepted restart."""
    from .agent_data.data_trace_edits import reset_provider_context_in
    with _agent_transaction(connection) as agent:
        return reset_provider_context_in(agent, agent_id, reset_at=reset_at, actor_ref=actor_ref)


def check_new_submission(connection: Any, execution_id: str, identity: SubmissionIdentity) -> None:
    """An expired queue receipt must never authorize re-executing a durable admission."""
    prefix = '"' + _database_schema("agent") + '".'
    existing = connection.execute(f"SELECT status,execution_submission FROM {prefix}executions WHERE execution_id=%s FOR UPDATE",
                                  (execution_id,)).fetchone()
    if existing is not None and existing["execution_submission"] is not None:
        if not identity.matches(existing["execution_submission"]["data"]["request_digest"]):
            raise ValueError("execution id already exists with a different request")
        raise ValueError("Execution was already submitted; scheduler receipt expired; read execution.record")
    if existing is not None and existing["status"] != "preparing":
        raise ValueError("Execution already exists without an available admission receipt; read execution.record")


def reserve(connection: Any, *, execution_id: str, agent_id: str, actor: str, provider: str, created_at: str) -> None:
    """Use the admitting owner's transaction for the single execution identity."""
    if not all((execution_id, agent_id, actor, provider, created_at)):
        raise ValueError("Execution reservation requires identity and provenance")
    prefix = '"' + _database_schema("agent") + '".'
    lock_agent_trace(connection, agent_id, prefix=prefix)
    table = '"' + _database_schema("agent") + '".executions'
    connection.execute(
        f"INSERT INTO {table}(execution_id,agent_id,actor_ref,provider,provider_turn_id,created_at,"
        "started_at,finished_at,status,usage_json) VALUES(%s,%s,%s,%s,'',%s,NULL,NULL,'preparing','{}') "
        "ON CONFLICT(execution_id) DO NOTHING", (execution_id,agent_id,actor,provider,created_at),
    )
    row = connection.execute(f"SELECT agent_id,actor_ref,provider FROM {table} WHERE execution_id=%s FOR UPDATE", (execution_id,)).fetchone()
    if (row["agent_id"],row["actor_ref"],row["provider"]) != (agent_id,actor,provider):
        raise ValueError("Execution identity refers to different immutable provenance")


def freeze_resident_request(connection, payload, *, execution_id, agent_id, actor):
    """Store preparation under its reserved ID. Only scheduler admission makes it claimable."""
    from .contracts import ExecutionRequest, execution_timestamp
    from .scheduler.rows import compact_json
    request = ExecutionRequest.from_payload(payload)
    if (request.execution_id, request.agent_id, request.actor) != (execution_id, agent_id, actor):
        raise ValueError("Prepared request does not belong to the reserved Resident execution")
    digest = SubmissionIdentity.from_request(request).digest
    table = '"' + _database_schema("execution_runtime") + '".executions'
    now = execution_timestamp()
    inserted = connection.execute(
        f"INSERT INTO {table}(execution_id,capability,actor,priority,correlation_id,request_json,"
        "request_digest,status,created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,'preparing',%s,%s) "
        "ON CONFLICT(execution_id) DO NOTHING",
        (execution_id, request.capability, actor, request.priority, request.correlation_id,
         compact_json(payload), digest, now, now),
    ).rowcount
    if not inserted:
        row = connection.execute(f"SELECT request_digest FROM {table} WHERE execution_id=%s",
                                 (execution_id,)).fetchone()
        if not row or row["request_digest"] != digest:
            raise ValueError("Execution already has another request")


def discard_prepared_request(connection, execution_id):
    table = '"' + _database_schema("execution_runtime") + '".executions'
    connection.execute(f"DELETE FROM {table} WHERE execution_id=%s AND status='preparing'", (execution_id,))


def finish_unsubmitted(connection, execution_id, *, status, finished_at, error=None):
    """Settle an unsubmitted reservation in the transaction releasing its Resident job."""
    if status not in TERMINAL_STATUSES:
        raise ValueError("Unsubmitted execution requires a terminal status")
    table = '"' + _database_schema("agent") + '".executions'
    changed = bool(connection.execute(
        f"UPDATE {table} SET status=%s,finished_at=%s,error=COALESCE(error,%s) WHERE execution_id=%s "
        "AND status IN ('preparing','queued') AND execution_submission IS NULL",
        (status, finished_at, error, execution_id),
    ).rowcount)
    if changed:
        discard_prepared_request(connection, execution_id)
    return changed


def unstarted_handoff(connection: Any, execution_id: str, *, actor: str) -> dict:
    """Read a handoff even after scheduler retention, with original actor scope."""
    prefix = '"' + _database_schema("agent") + '".'
    row = connection.execute(
        f"SELECT actor_ref,execution_handoff->'data' AS data_json FROM {prefix}executions "
        "WHERE execution_id=%s AND execution_handoff IS NOT NULL", (execution_id,),
    ).fetchone()
    if row is None:
        return {}
    if row['actor_ref'] != actor:
        raise PermissionError("execution belongs to another actor")
    return located_record(row['data_json'])['receipt']


def retarget_preparation(connection: Any, *, execution_id: str, replacement_execution_id: str,
                         agent_id: str, actor: str, provider: str, at: str) -> bool:
    """Replace only an unsubmitted preparation; its old provenance stays immutable."""
    prefix = '"' + _database_schema("agent") + '".'
    lock_agent_trace(connection, agent_id, prefix=prefix)
    row = connection.execute(
        f"SELECT agent_id,actor_ref,provider,status,execution_submission FROM {prefix}executions WHERE execution_id=%s FOR UPDATE",
        (execution_id,),
    ).fetchone()
    if row is None:
        raise KeyError(execution_id)
    if (row['agent_id'], row['actor_ref']) != (agent_id, actor):
        raise ValueError("Execution identity refers to different immutable provenance")
    if row['provider'] == provider:
        return False
    if row['status'] != 'preparing' or row['execution_submission'] is not None:
        raise ValueError("An admitted Execution cannot change Provider during default binding")
    if not replacement_execution_id or replacement_execution_id == execution_id:
        raise ValueError("Provider binding requires a new preparation identity")
    connection.execute(f"UPDATE {prefix}executions SET status='cancelled',finished_at=%s WHERE execution_id=%s",
                       (at, execution_id))
    discard_prepared_request(connection, execution_id)
    reserve(connection, execution_id=replacement_execution_id, agent_id=agent_id,
            actor=actor, provider=provider, created_at=at)
    record_unstarted_handoff(connection, agent_id=agent_id, performed_by=actor, at=at,
        receipt={'execution_id': execution_id, 'replacement_execution_id': replacement_execution_id,
                 'binding_id': 'resident:' + agent_id, 'operation_id': 'default-binding:' + execution_id})
    return True


def record_unstarted_handoff(connection: Any, *, agent_id: str, receipt: dict,
                             performed_by: str, at: str) -> None:
    with _agent_transaction(connection) as agent_connection:
        put_fact(agent_connection, receipt["execution_id"], kind="execution_handoff", created_at=at,
                      data={"receipt": receipt, "performed_by": performed_by})


def scheduler_transition(connection: Any, execution_id: str, event_type: str, at: str) -> None:
    if event_type not in TERMINAL_STATUSES | {'queued'}:
        return
    # Initialization is strict/versioned and cached by the domain owner.
    from .agent_data import data_executions as agent_data_executions
    from .agent_data.data_store import get_agent_data_store
    get_agent_data_store()
    prefix = '"' + _database_schema("agent") + '".'
    table = prefix + "executions"
    row = connection.execute(
        "SELECT request_json,status,created_at,result_json,error,request_digest,checkpoint_json FROM executions WHERE execution_id=%s",
        (execution_id,),
    ).fetchone()
    if row is None:
        raise KeyError(execution_id)
    request = located_record(row["request_json"])
    identity = (str(request["agent_id"]), str(request["actor"]), str(request["provider"]))
    lock_agent_trace(connection, identity[0], prefix=prefix)
    connection.execute(
        f"INSERT INTO {table}(execution_id,agent_id,actor_ref,provider,provider_turn_id,created_at,"
        "started_at,finished_at,status,usage_json) VALUES(%s,%s,%s,%s,'',%s,NULL,NULL,'preparing','{}') "
        "ON CONFLICT(execution_id) DO NOTHING",
        (execution_id, *identity, row["created_at"]),
    )
    current = connection.execute(
        f"SELECT agent_id,actor_ref,provider,status,usage_json FROM {table} WHERE execution_id=%s FOR UPDATE",
        (execution_id,),
    ).fetchone()
    if (current["agent_id"], current["actor_ref"], current["provider"]) != identity:
        raise ValueError("Execution identity refers to different immutable provenance")
    if event_type == "queued":
        from .contracts import ExecutionRequest
        digest = row["request_digest"]
        if not digest:
            raise ValueError("Execution admission requires its original request digest")
        with _agent_transaction(connection) as agent_connection:
            agent_data_executions.record_execution_submission_in(
                agent_connection, ExecutionRequest.from_payload(request), request_digest=digest,
                submitted_at=at,
            )
        if current["status"] == "preparing":
            connection.execute(f"UPDATE {table} SET status='queued' WHERE execution_id=%s", (execution_id,))
        return
    if row["status"] != event_type:
        raise ValueError("Scheduler outcome does not match its committed state")
    connection.execute("""
        UPDATE execution_input_controls c SET
            status = CASE WHEN e.checkpoint_json->'accepted_control_ids' ? c.control_id THEN 'delivered' ELSE 'failed' END,
            error = CASE WHEN e.checkpoint_json->'accepted_control_ids' ? c.control_id THEN '' ELSE 'provider_turn_finished_before_delivery' END,
            updated_at = %s
        FROM executions e WHERE e.execution_id=%s AND e.execution_id=c.execution_id AND c.status='pending'
    """, (at, execution_id))
    result = located_record(row["result_json"] or {})
    if event_type == "failed" and result.get("error_code") == ProviderTurnEnded.error_code:
        with _agent_transaction(connection) as agent_connection:
            put_fact(agent_connection, execution_id, kind="provider_turn_ended", created_at=at,
                          data=result["error_details"])
    if event_type in {"failed", "cancelled"} and row["error"]:
        connection.execute(f"UPDATE {table} SET error=COALESCE(error,%s) WHERE execution_id=%s",
                           (row["error"], execution_id))
    checkpoint = located_record(row["checkpoint_json"] or {})
    if current["status"] not in TERMINAL_STATUSES and event_type in {"failed", "cancelled"} and checkpoint.get("pending_session_binding"):
        from .durable_tasks import enqueue_binding
        enqueue_binding(connection, execution_id, request, checkpoint)
    from .providers.default_efforts import record_in
    record_in(connection, {**result, "provider": request["provider"]})
    if current["status"] in TERMINAL_STATUSES:
        if current["status"] != event_type:
            raise ValueError("Scheduler cannot replace a terminal Execution outcome")
        if result.get("accounted_usage"):
            from psycopg.types.json import Jsonb
            connection.execute(f"UPDATE {table} SET usage_json=jsonb_set(usage_json,'{{accounted}}',%s) "
                               "WHERE execution_id=%s", (Jsonb(result["accounted_usage"]), execution_id))
        return
    usage = dict(result.get("usage") or located_record(current["usage_json"] or {}))
    if result.get("accounted_usage"):
        usage["accounted"] = result["accounted_usage"]
    store = get_agent_data_store()
    with _agent_transaction(connection) as agent_connection:
        store.finish_execution_in(agent_connection, execution_id, status=event_type,
                                  finished_at=result.get("finished_at") or at,
                                  usage=usage)
