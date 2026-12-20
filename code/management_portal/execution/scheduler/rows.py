"""The vocabulary of scheduler rows: statuses, JSON columns, ownership and handover checkpoints."""
from __future__ import annotations

import time
from typing import Any

from management_common.database.time import epoch_seconds, iso_time
from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_common.operation.errors import OperationError

from ..providers.declarations import DECLARATIONS


ACTIVE_STATUSES = ("claimed", "running")

# Onboarding checks are disposable probes. Use the durable enqueue time and
# the existing check metadata so old checks and checks with no open UI expire too.
ACCOUNT_CHECK_DEADLINE_SECONDS = 180
ACCOUNT_CHECK_DEADLINE_CODE = "account_check_deadline"
ACCOUNT_CHECK_DEADLINE_SQL = f"""
    (NULLIF(request_json #>> '{{metadata,provider_account_check,account_id}}', '') IS NOT NULL
     AND created_at <= statement_timestamp() - interval '{ACCOUNT_CHECK_DEADLINE_SECONDS} seconds')
"""


# Queue scans need routing, account selection and binding fields. The worker
# receives the full request only after it has successfully claimed a row.
SCHEDULING_REQUEST_SQL = """jsonb_build_object(
    'execution_id', execution_id, 'service_type', request_json->'service_type',
    'operation', request_json->'operation', 'provider', request_json->'provider',
    'runtime_options', request_json->'runtime_options',
    'session', jsonb_build_object('backend_route_id', request_json #> '{session,backend_route_id}',
                                  'binding_id', request_json #> '{session,binding_id}'))"""


# Snapshots need cancellation and interruption state, never the Provider checkpoint.
SCHEDULING_CHECKPOINT_SQL = """CASE WHEN jsonb_typeof(checkpoint_json->'abandoned')='object'
    THEN jsonb_build_object('abandoned', jsonb_build_object('status', checkpoint_json #>> '{abandoned,status}'))
    END"""
PAYLOAD_FIELDS = """execution_id, capability, actor, priority, correlation_id, request_json, status,
    owner_worker_id, lease_expires_at, available_at, cancel_requested, attempts, error,
    acknowledged_at, created_at, updated_at"""


class ClaimFenced(OperationError, PermissionError):
    code = "execution.claim_lost"
    http_status = 403
    commit_state = "not_committed"


def compact_json(value: object) -> str:
    return json_text(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def json_object(value: object) -> dict[str, Any]:
    """Decode a native database object; SQL absence keeps the empty object contract."""
    return located_record(value) if isinstance(value, dict) else {}


def turn_kept_running(checkpoint: dict[str, Any]) -> bool:
    """Whether an unfinished Provider turn may outlive its Worker."""
    provider = DECLARATIONS.get(str(checkpoint.get("provider") or ""))
    return bool(provider and provider.handover_keeps_turn and checkpoint.get("turn_id")
                and not checkpoint.get("provider_completed")
                and not isinstance(checkpoint.get("abandoned"), dict))


def row_payload(
    row: Any,
    *,
    include_result: bool = True,
) -> dict[str, Any]:
    checkpoint = json_object(row["checkpoint_json"])
    return {
        "execution_id": str(row["execution_id"]),
        "capability": str(row["capability"]),
        "actor": str(row["actor"]),
        "priority": int(row["priority"]),
        "correlation_id": str(row["correlation_id"]),
        "request": {} if row["acknowledged_at"] is not None else json_object(row["request_json"]),
        "status": str(row["status"]),
        "owner_worker_id": str(row["owner_worker_id"]),
        "lease_expires_at": (epoch_seconds(row["lease_expires_at"]) or 0.0),
        "available_at": (epoch_seconds(row["available_at"]) or 0.0),
        # A cancelled turn whose lost Worker's Provider work still waits to
        # be interrupted is stopping too.
        "cancel_requested": bool(row["cancel_requested"]) or (
            (checkpoint.get("abandoned") or {}).get("status") == "cancelled"
        ),
        "attempts": int(row["attempts"]),
        "checkpoint": checkpoint,
        "result": json_object(row["result_json"]) if include_result else {},
        "error": str(row["error"]),
        "acknowledged_at": (iso_time(row["acknowledged_at"]) or ""),
        "created_at": (iso_time(row["created_at"]) or ""),
        "updated_at": (iso_time(row["updated_at"]) or ""),
    }


def assert_owner(
    row: Any | None,
    *,
    worker_id: str,
    claim_token: str,
) -> Any:
    if row is None:
        raise KeyError("execution not found")
    if (
        row["owner_worker_id"] != worker_id
        or row["claim_token"] != claim_token
    ):
        raise ClaimFenced("execution claim ownership changed")
    # Recovery is periodic. Check the deadline after any row lock wait, even
    # while the expired owner's token is still present in the database.
    deadline = epoch_seconds(row["lease_expires_at"])
    if deadline is None or deadline <= time.time():
        raise ClaimFenced("execution claim lease expired")
    return row


def lock_claim(connection: Any, execution_id: str, worker_id: str, claim_token: str,
               action: str = "", *, fields: str = "") -> Any:
    """Lock the current claim and validate ownership before checking state.

    Only select the extra columns needed by this operation (static SQL).
    Streaming events and heartbeats must not load the full request.
    """
    extra = f", {fields}" if fields else ""
    row = assert_owner(connection.execute(
        f"SELECT status, owner_worker_id, claim_token, lease_expires_at{extra} "
        "FROM executions WHERE execution_id = %s FOR UPDATE", (execution_id,),
    ).fetchone(), worker_id=worker_id, claim_token=claim_token)
    if row["status"] not in ACTIVE_STATUSES:
        if action:
            raise RuntimeError(f"cannot {action} in state {row['status']}")
        raise PermissionError("execution claim is no longer active")
    return row


def handover_checkpoint(
    checkpoint: dict[str, Any], worker_id: str,
) -> dict[str, Any]:
    payload = dict(checkpoint)
    payload["turn_start_reason"] = "backend_service_update"
    if payload.get("turn_id") and not payload.get("provider_completed"):
        payload["worker_handover"] = {
            "worker_id": worker_id,
            "turn_id": str(payload["turn_id"]),
            "backend_session_id": str(payload.get("backend_session_id") or ""),
        }
        provider = DECLARATIONS.get(str(payload.get("provider") or ""))
        if provider is not None and provider.handover_keeps_turn and payload.get("operation") == "turn":
            # The turn goes on in the Provider's daemon; the next Worker
            # attaches to it instead of asking it again.
            payload["worker_handover"]["turn_kept_running"] = True
    return payload
