"""Recovery of released work: cancellations, abandoned Provider turns and expired leases."""
from __future__ import annotations

import time
from typing import Any, Literal

from management_common.database.time import instant

from ..contracts import ExecutionResult, execution_timestamp
from .changes import SchedulerChanges
from .rows import ACCOUNT_CHECK_DEADLINE_CODE, ACCOUNT_CHECK_DEADLINE_SQL, compact_json, json_object, turn_kept_running
from ..recovery_checkpoint import checkpoint_resumable


_LEASE_FAILURE = "execution worker lease expired after backend execution started"
_LEASE_CANCELLED = "execution cancellation finalized after worker lease expired"


class LeaseRecovery:
    """Settles executions whose Worker released them or lost its lease."""

    def __init__(self, changes: SchedulerChanges) -> None:
        self.changes = changes

    def finish_released(
        self, connection: Any, row: Any, status: Literal["cancelled", "failed"], *,
        error: str, details: dict[str, Any], error_code: str = "",
        unstarted_handoff: dict[str, Any] | None = None,
    ) -> None:
        """End a locked execution after release, expiry or before its first claim."""
        execution_id = str(row["execution_id"])
        cancelled = status == "cancelled"
        checkpoint = json_object(row["checkpoint_json"]) if cancelled else {}
        result = ExecutionResult(
            execution_id=execution_id, status=status, error=error, error_code=error_code,
            backend_session_id=str(checkpoint.get("backend_session_id") or ""),
        ).to_payload()
        accounted = json_object(row["usage_accounted_json"])
        if accounted:
            result["accounted_usage"] = accounted
        if unstarted_handoff is not None:
            result["unstarted_handoff"] = unstarted_handoff
        connection.execute(
            """UPDATE executions SET status = %s, cancel_requested = %s, result_json = %s,
                      error = %s, owner_worker_id = '', claim_token = '', lease_expires_at = NULL,
                      updated_at = %s WHERE execution_id = %s""",
            # Let PostgreSQL infer the flag type for both BIGINT and BOOLEAN stores.
            (status, "1" if cancelled else "0", compact_json(result), error, execution_timestamp(), execution_id),
        )
        self.changes.event(connection, execution_id, status, details)

    def request_cancellation(self, connection: Any, row: Any, *,
                             details: dict[str, Any], error_code: str = "") -> None:
        """Cancel a locked nonterminal row, retaining any live Provider turn for interruption."""
        execution_id = str(row["execution_id"])
        checkpoint = json_object(row["checkpoint_json"])
        reason = details["reason"]
        now = execution_timestamp()
        if row["status"] == "queued":
            abandoned = checkpoint.get("abandoned")
            if isinstance(abandoned, dict):
                checkpoint = {**checkpoint, "abandoned": {**abandoned, "status": "cancelled"}}
            elif turn_kept_running(checkpoint):
                abandoned = {
                    "status": "cancelled",
                    "error": reason or "execution cancelled during worker handover",
                    "previous_worker_id": str((checkpoint.get("worker_handover") or {}).get("worker_id") or ""),
                }
                checkpoint = {**checkpoint, "resumable": False, "abandoned": abandoned}
            else:
                self.finish_released(
                    connection, row, "cancelled", error=reason or "cancelled before execution",
                    details=details, error_code=error_code,
                )
                return
            # Backoff applies to resuming a turn, never to stopping it.
            connection.execute(
                """UPDATE executions SET checkpoint_json = %s, available_at = 'epoch'::timestamptz,
                          updated_at = %s WHERE execution_id = %s""",
                (compact_json(checkpoint), now, execution_id),
            )
        else:
            connection.execute(
                "UPDATE executions SET cancel_requested = '1', updated_at = %s WHERE execution_id = %s",
                (now, execution_id),
            )
        self.changes.event(connection, execution_id, "cancellation_requested", details)

    def expire_account_checks(self, connection: Any) -> int:
        """Settle account probes even if every Worker and browser is offline."""
        rows = connection.execute(
            f"""
            SELECT execution_id, status, checkpoint_json, usage_accounted_json
            FROM executions
            WHERE status IN ('queued', 'claimed', 'running') AND cancel_requested = '0'
              AND {ACCOUNT_CHECK_DEADLINE_SQL}
              AND (checkpoint_json #>> '{{abandoned,status}}') IS DISTINCT FROM 'cancelled'
            ORDER BY created_at
            LIMIT 100
            FOR UPDATE SKIP LOCKED
            """,
        ).fetchall()
        for row in rows:
            self.request_cancellation(
                connection, row,
                details={"reason": "account check deadline exceeded", "code": ACCOUNT_CHECK_DEADLINE_CODE},
                error_code=ACCOUNT_CHECK_DEADLINE_CODE,
            )
        return len(rows)

    def cancel_unclaimed_account_checks(self, account_id: str, *, actor: str) -> None:
        """Withdraw probes selected by the authorized account deletion."""
        with self.changes.connect() as connection:
            # The same row lock arbitrates against Worker claims. A skipped row
            # still counts as busy in the deletion handler, as does requeued work.
            rows = connection.execute(
                """
                SELECT execution_id, actor, checkpoint_json, usage_accounted_json
                FROM executions
                WHERE status = 'queued' AND attempts = 0 AND owner_worker_id = ''
                  AND checkpoint_json = '{}'::jsonb
                  AND request_json #>> '{metadata,provider_account_check,account_id}' = %s
                ORDER BY execution_id
                FOR UPDATE SKIP LOCKED
                """,
                (account_id,),
            ).fetchall()
            reason = "account deletion requested while connection check was queued"
            for row in rows:
                self.finish_released(
                    connection, row, "cancelled", error=reason,
                    details={"actor": actor, "request_actor": row["actor"], "reason": reason},
                )

    def requeue_abandoned_provider_work(
        self, connection: Any, row: Any, checkpoint: dict[str, Any], *,
        cancelled_error: str = _LEASE_CANCELLED,
    ) -> bool:
        """A lost Worker's Provider work is interrupted before its execution ends.

        The Provider runs a turn outside the Worker (Codex app server, Claude
        Code daemon, DSH process, Kimi server), so it keeps running when its
        Worker dies.  A turn or compaction that cannot be resumed (cancelled,
        or its turn not yet confirmed by the Provider) would otherwise end
        while its Provider work goes on, and the Resident would look idle.
        It returns to the queue marked ``abandoned``: the next Worker only
        interrupts that work and then ends the execution as failed (or
        cancelled).  The execution stays active until then.
        """

        running = row["status"] == "running"
        previous = str(row["owner_worker_id"] or "")
        abandoned = checkpoint.get("abandoned")
        if isinstance(abandoned, dict):
            # Only active claims reach this path. Queued stops are handled
            # by request_cancellation. Do not enqueue a second interrupt.
            if running and abandoned.get("status") == "cancelled":
                self.finish_released(
                    connection, row, "cancelled", error=str(abandoned.get("error") or "cancelled"),
                    details={"reason": "worker lost while interrupting abandoned provider work",
                             "previous_worker_id": previous},
                )
                return True
            return False
        # A completed checkpoint leaves no Provider work to interrupt, even
        # when cancellation prevents normal recovery of the saved result.
        if checkpoint.get("provider_completed") or (not running and not turn_kept_running(checkpoint)):
            return False
        request = json_object(row["request_json"])
        if request.get("service_type") != "agent_session" or request.get("operation") not in ("turn", "compact"):
            return False
        cancelled = bool(row["cancel_requested"])
        abandoned = {
            "status": "cancelled" if cancelled else "failed",
            "error": cancelled_error if cancelled else _LEASE_FAILURE,
            "previous_worker_id": previous,
        }
        execution_id = str(row["execution_id"])
        connection.execute(
            "\n            UPDATE executions\n            SET status = 'queued', cancel_requested = '0', checkpoint_json = %s,\n                owner_worker_id = '', claim_token = '', lease_expires_at = NULL,\n                updated_at = %s\n            WHERE execution_id = %s\n            ",
            (compact_json({**checkpoint, "resumable": False, "abandoned": abandoned}), execution_timestamp(), execution_id),
        )
        self.changes.event(
            connection,
            execution_id,
            "requeued",
            {
                "reason": "worker lost; interrupt its provider work before ending",
                "previous_worker_id": previous,
                "abandoned": abandoned,
            },
        )
        return True

    def recover_expired(self, connection: Any) -> int:
        # A row another transaction holds is being renewed or recovered
        # elsewhere; the next maintenance pass looks at it again.
        rows = connection.execute(
            """SELECT execution_id, owner_worker_id, status, cancel_requested,
                      checkpoint_json, request_json, usage_accounted_json
               FROM executions
               WHERE status IN ('claimed', 'running') AND lease_expires_at <= %s
               FOR UPDATE SKIP LOCKED""",
            (instant(time.time()),),
        ).fetchall()
        for row in rows:
            execution_id = str(row["execution_id"])
            checkpoint = json_object(row["checkpoint_json"])
            cancelled = bool(row["cancel_requested"])
            resumable = not cancelled and checkpoint_resumable(checkpoint, json_object(row["request_json"]))
            if not resumable or isinstance(checkpoint.get("abandoned"), dict):
                if self.requeue_abandoned_provider_work(connection, row, checkpoint):
                    continue
            previous = row["owner_worker_id"]
            if cancelled or (row["status"] == "running" and not resumable):
                self.finish_released(
                    connection, row, "cancelled" if cancelled else "failed",
                    error=_LEASE_CANCELLED if cancelled else _LEASE_FAILURE,
                    details={"previous_worker_id": previous, "reason": (
                        "worker lease expired after cancellation" if cancelled else "worker lease expired after start"
                    )},
                )
                continue
            connection.execute(
                """UPDATE executions SET status = 'queued', owner_worker_id = '', claim_token = '',
                          lease_expires_at = NULL, updated_at = %s WHERE execution_id = %s""",
                (execution_timestamp(), execution_id),
            )
            self.changes.event(connection, execution_id, "requeued", {
                "reason": "worker lease expired with resumable provider turn" if checkpoint else "worker lease expired",
                "previous_worker_id": previous, "checkpoint": checkpoint,
            })
        return len(rows)
