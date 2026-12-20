"""Claims: a Worker taking the next admitted execution under a lease."""
from __future__ import annotations

import secrets
import time
from typing import Any

from management_common.database.time import epoch_seconds, instant

from ..contracts import execution_timestamp
from .admission import Admission, pending_bindings, record_actor_dispatch
from .capacity import ActiveRequests, SchedulerCapacity
from .changes import SHARED_SCHEDULER_POLL_SECONDS, SchedulerChanges
from .rows import ACCOUNT_CHECK_DEADLINE_SQL, PAYLOAD_FIELDS, SCHEDULING_CHECKPOINT_SQL, SCHEDULING_REQUEST_SQL, json_object, row_payload


def _try_binding_claim(connection: Any, binding_id: str) -> bool:
    """Reserve a session binding for this claim without waiting.

    One binding runs one execution at a time. A claimer that finds the
    binding reserved by a concurrent claim skips that candidate.
    """
    row = connection.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(current_schema() || ':binding:' || %s, 0)) AS reserved",
        (binding_id,),
    ).fetchone()
    return bool(row["reserved"])


class Claims:
    """Claims of queued executions and the waits between them."""

    def __init__(self, changes: SchedulerChanges, capacity: SchedulerCapacity, admission: Admission,
                 active_requests: ActiveRequests, *, default_lease_seconds: int) -> None:
        self.changes = changes
        self.capacity = capacity
        self.admission = admission
        self.active_requests = active_requests
        self.default_lease_seconds = default_lease_seconds

    def _claim_candidate(
        self, connection: Any, row: Any, request: dict[str, Any], *,
        worker_id: str, token: str, lease_expires_at: Any, now: str,
    ) -> Any | None:
        """Take one queued execution unless a concurrent claim took it or its binding."""
        binding = str((request.get("session") or {}).get("binding_id") or "")
        if binding:
            if not _try_binding_claim(connection, binding):
                return None
            # A claim of this binding that committed after the admission read
            # is visible now that the binding is reserved.
            if any(
                str((active.get("session") or {}).get("binding_id") or "") == binding
                for _execution_id, active in self.active_requests.scheduling_requests(connection)
            ):
                return None
            if pending_bindings(connection, binding):
                return None
        # A reroute or a claim/requeue cycle can leave the row queued with
        # different admission inputs. Only claim the version we evaluated.
        return connection.execute(
            f"""
            UPDATE executions
            SET status = 'claimed', owner_worker_id = %s, claim_token = %s,
                lease_expires_at = %s, available_at = 'epoch'::timestamptz,
                attempts = attempts + 1, updated_at = %s
            WHERE execution_id = (
                SELECT execution_id FROM executions
                WHERE execution_id = %s AND xmin::text = %s
                  AND status = 'queued' AND cancel_requested = '0'
                  AND (jsonb_typeof(checkpoint_json->'abandoned') = 'object'
                       OR NOT {ACCOUNT_CHECK_DEADLINE_SQL})
                FOR UPDATE SKIP LOCKED
            ) RETURNING {PAYLOAD_FIELDS}, checkpoint_json, result_json
            """,
            (worker_id, token, lease_expires_at, now, str(row["execution_id"]), row["row_version"]),
        ).fetchone()

    def claim(
        self,
        *,
        worker_id: str,
        capabilities: list[str],
        lease_seconds: int | None = None,
        wake_times: list[float] | None = None,
    ) -> dict[str, Any]:
        supported = {
            str(item or "").strip()
            for item in capabilities
            if str(item or "").strip()
        }
        if not supported:
            raise ValueError("worker must support at least one capability")
        duration = max(15, int(lease_seconds or self.default_lease_seconds))
        # Claims run side by side. Expired leases and stale Workers are
        # recovered by maintain(); capacity, quota and dispatch pacing are
        # read without a global lock. Paced accounts reserve their dispatch
        # window without waiting, then reread the deadline before claiming.
        # The execution row and its session binding are also atomic.
        with self.changes.connect() as connection:
            # Take the heartbeat's row lock before checking eligibility. A
            # rollout may already be changing this Worker to draining.
            worker = connection.execute(
                "SELECT state FROM execution_workers WHERE worker_id = %s FOR NO KEY UPDATE",
                (worker_id,),
            ).fetchone()
            if worker is None:
                connection.commit()
                return {"claimed": False, "reason": "worker_not_registered"}
            if worker["state"] != "active":
                connection.commit()
                # A standby Worker waits for activation; a draining or offline
                # one was stopped and leaves.
                return {
                    "claimed": False,
                    "reason": "worker_not_active",
                    "worker_state": str(worker["state"]),
                }
            if self.changes.waits_stopped:
                return {"claimed": False, "reason": "service_closing"}
            now_epoch = time.time()
            connection.execute(
                '\n                UPDATE execution_workers\n                SET heartbeat_at = %s, updated_at = %s\n                WHERE worker_id = %s\n                ',
                (instant(now_epoch), execution_timestamp(), worker_id),
            )
            candidates = connection.execute(
                f"""
                SELECT execution_id, xmin::text AS row_version, capability, actor, priority,
                       {SCHEDULING_REQUEST_SQL} AS scheduling_request, created_at,
                       {SCHEDULING_CHECKPOINT_SQL} AS checkpoint_json
                FROM executions
                WHERE status = 'queued' AND cancel_requested = '0'
                  AND capability = ANY(%s) AND available_at <= %s
                ORDER BY priority DESC, created_at ASC
                """,
                (sorted(supported), instant(now_epoch)),
            ).fetchall()
            if not candidates:
                return self._unclaimed(connection, supported, now_epoch, set(), wake_times)
            eligible_candidates: list[Any] = []
            # A lost Worker's Provider work waiting to be interrupted makes no
            # model call: it passes capacity and dispatch pacing.
            interrupt_candidates: list[Any] = []
            requests = {row["execution_id"]: json_object(row["scheduling_request"]) for row in candidates}
            admission = self.admission.admission_snapshot(connection, list(requests.values()), now=now_epoch)
            blocked = set()
            for row in candidates:
                checkpoint = json_object(row["checkpoint_json"])
                interrupt_only = isinstance(checkpoint.get("abandoned"), dict)
                reason = self.admission.admission_reason(requests[row["execution_id"]], 0, admission, checkpoint=checkpoint)
                if reason != "ready":
                    blocked.add(reason)
                    continue
                (interrupt_candidates if interrupt_only else eligible_candidates).append(row)
            fair_candidates = self.admission.fair_queue_order(
                connection,
                eligible_candidates,
            )
            token = secrets.token_hex(24)
            now = execution_timestamp()
            candidate = None
            dispatch_blocked_keys: set[str] = set()
            interrupt_ids = {row["execution_id"] for row in interrupt_candidates}
            for option in [*interrupt_candidates, *fair_candidates]:
                request = requests[option["execution_id"]]
                # Record dispatch under the key we actually reserved, even
                # if the account catalog changes before we write the window.
                capacity_key = self.capacity.capacity_key(request)
                if option["execution_id"] not in interrupt_ids:
                    if capacity_key in dispatch_blocked_keys or not self.capacity.try_dispatch(connection, capacity_key):
                        dispatch_blocked_keys.add(capacity_key)
                        blocked.add("dispatch_interval")
                        continue
                candidate = self._claim_candidate(
                    connection, option, request,
                    worker_id=worker_id, token=token,
                    lease_expires_at=instant(now_epoch + duration), now=now,
                )
                if candidate is not None:
                    break
            if candidate is None:
                if wake_times is not None and "dispatch_interval" in blocked:
                    wake_times.extend(
                        state["next_dispatch_at"] for state in admission["dispatch"].values()
                        if state["next_dispatch_at"] > now_epoch
                    )
                return self._unclaimed(connection, supported, now_epoch, blocked, wake_times)
            execution_id = str(candidate["execution_id"])
            interrupt_only = execution_id in interrupt_ids
            dispatch_state = (
                {"interval_seconds": 0, "next_dispatch_at": 0} if interrupt_only
                else self.capacity.reserve_capacity_dispatch(
                    connection,
                    capacity_key,
                    now_epoch=time.time(),
                )
            )
            if not interrupt_only:
                record_actor_dispatch(
                    connection,
                    actor=str(candidate["actor"]),
                    priority=int(candidate["priority"]),
                    now_epoch=now_epoch,
                )
            self.changes.event(
                connection,
                execution_id,
                "claimed",
                {
                    "worker_id": worker_id,
                    "lease_seconds": duration,
                    "capacity_key": capacity_key,
                    "dispatch_interval_seconds": dispatch_state[
                        "interval_seconds"
                    ],
                    "next_dispatch_at": dispatch_state[
                        "next_dispatch_at"
                    ],
                },
            )
            connection.commit()
        return {
            "claimed": True,
            "claim_token": token,
            "execution": row_payload(candidate),
        }

    @staticmethod
    def _unclaimed(connection: Any, supported: set[str], now_epoch: float,
                   blocked: set[str], wake_times: list[float] | None) -> dict[str, Any]:
        # Use the candidate cutoff, even if the first deferred job has become
        # due during admission. Only maintenance can requeue an expired lease.
        reason = next((r for r in ("runtime_update", "capacity", "dispatch_interval") if r in blocked), None)
        if reason is None or wake_times is not None:
            row = connection.execute(
                """SELECT MIN(available_at) AS due FROM executions
                   WHERE status = 'queued' AND cancel_requested = '0'
                     AND capability = ANY(%s) AND available_at > %s""",
                (sorted(supported), instant(now_epoch)),
            ).fetchone()
            if row["due"] is not None:
                if wake_times is not None:
                    wake_times.append(epoch_seconds(row["due"]))
                reason = reason or "deferred"
        connection.commit()  # Persist the polling worker's heartbeat.
        return {"claimed": False, "reason": reason or "empty"}

    def claim_wait(
        self,
        *,
        worker_id: str,
        capabilities: list[str],
        lease_seconds: int | None = None,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        with self.changes.change_notifications():
            while True:
                seen = self.changes.change_generation("claim")
                wake_times: list[float] = []
                result = self.claim(
                    worker_id=worker_id,
                    capabilities=capabilities,
                    lease_seconds=lease_seconds,
                    wake_times=wake_times,
                )
                if result.get("claimed") or result.get("reason") in {
                    "worker_not_active",
                    "worker_not_registered",
                    "service_closing",
                }:
                    return result
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.changes.waits_stopped:
                    return result
                delay = min(remaining, SHARED_SCHEDULER_POLL_SECONDS)
                if wake_times:
                    delay = min(delay, max(0.05, min(wake_times) - time.time()))
                self.changes.wait_for_change_signal("claim", seen, delay)
