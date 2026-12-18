"""Views of executions: snapshots, batched states and waits for their changes."""
from __future__ import annotations

import time
from functools import lru_cache
from collections.abc import Mapping
from typing import Any

from management_common.database.time import epoch_seconds, instant, iso_time

from ..contracts import TERMINAL_STATUSES, ExecutionSnapshot
from .admission import Admission
from .changes import SHARED_SCHEDULER_POLL_SECONDS, SchedulerChanges
from .rows import PAYLOAD_FIELDS, SCHEDULING_CHECKPOINT_SQL, SCHEDULING_REQUEST_SQL, assert_owner, json_object, row_payload


class SchedulerViews:
    """Reads of executions as their callers see them."""

    def __init__(self, changes: SchedulerChanges, admission: Admission) -> None:
        self.changes = changes
        self.admission = admission
        # The durable submission identity outlives the scheduler row and
        # prevents reusing an execution ID for a different actor after pruning.
        self._wait_owner = lru_cache(maxsize=2048)(self.actor_of)

    def snapshot(
        self,
        execution_id: str,
        *,
        actor: str | None = None,
        after_sequence: int = 0,
        include_events: bool = True,
        include_result: bool = True,
        claim: tuple[str, str] | None = None,
    ) -> ExecutionSnapshot:
        # PostgreSQL rows and transient in-memory events form one projection.
        # Events are read after the row and published only after their commit,
        # so a snapshot may show an event its row does not yet show, never the
        # reverse: a reader that stops at a terminal row has every event.
        with self.changes.connect() as connection:
            fields = [PAYLOAD_FIELDS, f"{SCHEDULING_CHECKPOINT_SQL} AS checkpoint_json"]
            if claim is not None:
                fields.append("claim_token")
            if include_result:
                fields.append("result_json")
            if include_events:
                fields.append("started")
            owner = " AND actor=%s" if actor is not None else ""
            row = connection.execute(
                f"SELECT {', '.join(fields)} FROM executions WHERE execution_id=%s AND status <> 'preparing'{owner}",
                (execution_id, actor) if actor is not None else (execution_id,),
            ).fetchone()
            if row is None:
                raise KeyError(execution_id)
            if claim is not None:
                assert_owner(row, worker_id=claim[0], claim_token=claim[1])
            payload = row_payload(
                row,
                include_result=include_result,
            )
            queue_state = self.admission.queued_execution_state(
                connection,
                row,
                payload,
            )
            events = (
                self.changes.events(
                    execution_id, started=row["started"], after_sequence=after_sequence,
                )
                if include_events
                else []
            )
        scheduler_state = {
            key: payload[key]
            for key in (
                "capability",
                "priority",
                "correlation_id",
                "status",
                "owner_worker_id",
                "lease_expires_at",
                "cancel_requested",
                "attempts",
                "acknowledged_at",
                "created_at",
                "updated_at",
            )
        }
        scheduler_state.update(queue_state)
        return {
            "execution_id": execution_id,
            "actor": payload["actor"],
            "status": payload["status"],
            "request": payload["request"],
            "events": events,
            "result": payload["result"],
            "error": payload["error"],
            "scheduler": scheduler_state,
        }

    def tool_observations(self, execution_id: str, resident_id: str) -> list[dict]:
        from ..resident.mcp_observations import observation
        with self.changes.connect() as connection:
            row = connection.execute(
                "SELECT checkpoint_json #> '{capability_assembly,observations}' AS observations "
                "FROM executions WHERE execution_id=%s AND request_json->>'agent_id'=%s",
                (execution_id, resident_id),
            ).fetchone()
        observations = row["observations"] if row is not None else None
        return [safe for item in observations or [] if (safe := observation(item))]

    def input_diagnostics(self, execution_id: str, *, resident_id: str) -> dict[str, Any] | None:
        """Lifecycle facts only, after the RPC has authorized the admitted input."""
        with self.changes.connect() as connection:
            row = connection.execute(
                "SELECT e.status,e.owner_worker_id,e.lease_expires_at,e.updated_at,e.cancel_requested,e.attempts,"
                "w.state AS owner_worker_state,w.heartbeat_at AS owner_worker_heartbeat_at,"
                "request_json->>'agent_id' AS request_agent_id,"
                "jsonb_build_object("
                "'provider_started',checkpoint_json->'provider_started',"
                "'provider_completed',checkpoint_json->'provider_completed',"
                "'resumable',checkpoint_json->'resumable',"
                "'turn_id_recorded',length(checkpoint_json->>'turn_id')>0,"
                "'provider_phase',checkpoint_json#>'{provider_recovery_state,phase}',"
                "'abandoned',jsonb_typeof(checkpoint_json->'abandoned')='object',"
                "'abandoned_status',checkpoint_json#>'{abandoned,status}') AS recovery "
                "FROM executions e LEFT JOIN execution_workers w ON w.worker_id=e.owner_worker_id "
                "WHERE e.execution_id=%s", (execution_id,),
            ).fetchone()
        if row is None:
            return None
        if row['request_agent_id'] is not None and row['request_agent_id'] != resident_id:
            raise KeyError(execution_id)
        recovery = row['recovery']
        phase = recovery.get('provider_phase')
        abandoned_status = recovery.get('abandoned_status')
        worker_state = row['owner_worker_state']
        return {
            'source': 'scheduler', 'status': row['status'],
            'owner_worker_id': row['owner_worker_id'],
            'lease_expires_at': iso_time(row['lease_expires_at']),
            'updated_at': iso_time(row['updated_at']),
            'cancel_requested': bool(row['cancel_requested']), 'attempts': row['attempts'],
            'owner_worker': {
                'state': worker_state if worker_state in ('standby', 'active', 'draining', 'offline') else 'unknown',
                'heartbeat_at': iso_time(row['owner_worker_heartbeat_at']) or 'unknown',
            },
            'recovery': {
                **{key: recovery[key] if type(recovery.get(key)) is bool else 'unknown'
                   for key in ('provider_started', 'provider_completed', 'resumable', 'turn_id_recorded', 'abandoned')},
                'provider_recovery_state': {'phase': phase if phase in ('prompt_sent', 'completed', 'ready_to_continue') else 'unknown'},
                'abandoned_status': abandoned_status if abandoned_status in TERMINAL_STATUSES else 'unknown',
            },
            'native_turn_state': 'unknown',
        }

    def states(self, executions: Mapping[str, str]) -> dict[str, Any]:
        """Batch control state; never fetch prompts, results or queue ranking."""
        if not executions:
            return {}
        with self.changes.connect() as connection:
            rows = connection.execute(
                "SELECT execution_id,actor,status,cancel_requested,available_at,"
                f"{SCHEDULING_CHECKPOINT_SQL} AS scheduling_checkpoint,"
                f"CASE WHEN status='queued' THEN {SCHEDULING_REQUEST_SQL} END AS scheduling_request "
                "FROM executions WHERE execution_id=ANY(%s) AND status <> 'preparing'", (list(executions),),
            ).fetchall()
            rows = [row for row in rows if row['actor'] == executions[row['execution_id']]]
            queued = [row for row in rows if row['status'] == 'queued']
            reasons = {}
            if queued:
                requests = {row["execution_id"]: dict(row["scheduling_request"]) for row in queued}
                admission = self.admission.admission_snapshot(connection, list(requests.values()))
                for row in queued:
                    reasons[row["execution_id"]] = self.admission.admission_reason(
                        requests[row["execution_id"]], epoch_seconds(row["available_at"]), admission,
                        checkpoint=json_object(row["scheduling_checkpoint"]),
                    )
        return {row['execution_id']: {
            'execution_id': row['execution_id'], 'status': row['status'],
            'scheduler': {
                'cancel_requested': bool(row['cancel_requested']) or ((row['scheduling_checkpoint'] or {}).get('abandoned') or {}).get('status') == 'cancelled',
                **({'queue_reason': reasons[row['execution_id']]} if row['execution_id'] in reasons else {}),
            },
        } for row in rows}

    def actor_of(self, execution_id: str) -> str:
        """The submitting actor, without reading the whole row."""
        with self.changes.connect() as connection:
            row = connection.execute(
                "SELECT actor FROM executions WHERE execution_id = %s AND status <> 'preparing'",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise KeyError(execution_id)
        return str(row["actor"])

    def wait_for_change(
        self,
        execution_id: str,
        *,
        actor: str | None = None,
        after_updated_at: str = "",
        after_sequence: int = 0,
        include_events: bool = True,
        include_result: bool = True,
        timeout_seconds: float = 30.0,
        quiet_reply: bool = False,
    ) -> dict[str, Any]:
        """Return the snapshot once it changes or the wait ends.

        Quiet timeouts omit the full request. The submitting actor is immutable.
        Row existence and terminal state are always read from the scheduler.
        """
        if actor is not None and self._wait_owner(execution_id) != actor:
            raise KeyError(execution_id)
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))

        def full_snapshot() -> dict[str, Any]:
            return self.snapshot(
                execution_id, actor=actor,
                after_sequence=after_sequence,
                include_events=include_events,
                include_result=include_result,
            )

        signal = self.changes.execution_signal(execution_id, include_events=include_events)
        with self.changes.change_notifications():
            while True:
                if not after_updated_at:
                    return full_snapshot()
                with signal:
                    seen = signal.generation
                with self.changes.connect() as connection:
                    row = connection.execute(
                        'SELECT status, updated_at FROM executions WHERE execution_id = %s',
                        (execution_id,),
                    ).fetchone()
                if row is None:
                    raise KeyError(execution_id)
                has_events = include_events and any(
                    int(item.get("sequence") or 0) > max(0, int(after_sequence))
                    for item in self.changes.transient_events(execution_id)
                )
                remaining = deadline - time.monotonic()
                if (
                    str(row["status"] or "") in TERMINAL_STATUSES
                    or (iso_time(row["updated_at"]) or "") != after_updated_at
                    or has_events
                ):
                    return full_snapshot()
                if remaining <= 0 or self.changes.waits_stopped:
                    if quiet_reply:
                        return {
                            "execution_id": execution_id,
                            "status": str(row["status"] or ""),
                            "unchanged": True,
                        }
                    return full_snapshot()
                with signal:
                    if not self.changes.waits_stopped and signal.generation == seen:
                        delay = remaining if self.changes.listening else min(remaining, SHARED_SCHEDULER_POLL_SECONDS)
                        signal.wait(delay)
                    hint = signal.status_hint if signal.generation != seen else None
                if hint and hint[1] and (hint[0] in TERMINAL_STATUSES or iso_time(instant(hint[1])) != after_updated_at):
                    return full_snapshot()
