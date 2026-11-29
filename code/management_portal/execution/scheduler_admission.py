"""Admission: whether queued work may be claimed now, and in which fair order."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any

from management_common.database_time import epoch_seconds, instant

from .contracts import execution_timestamp
from .scheduler_capacity import (
    ActiveRequests,
    SchedulerCapacity,
    capacity_settings,
    record_dispatch_row,
)
from .scheduler_quota import SchedulerQuota
from .scheduler_rows import json_object
from .provider_activation import admitting_providers
from .recovery_checkpoint import checkpoint_resumable


def _queue_reason(*, paused, deferred, capacity, dispatch_wait, binding_busy):
    if paused:
        return 'quota_reserve'
    if deferred:
        return 'deferred'
    if not capacity:
        return 'capacity'
    if dispatch_wait:
        return 'dispatch_interval'
    if binding_busy:
        return 'session_binding'
    return 'ready'


def record_actor_dispatch(
    connection: Any,
    *,
    actor: str,
    priority: int,
    now_epoch: float,
) -> None:
    record_dispatch_row(
        connection, "execution_actor_dispatch_state", {"priority": priority, "actor": actor},
        {"last_dispatched_at": instant(now_epoch), "updated_at": execution_timestamp()},
    )


class Admission:
    """Admission inputs, reasons and the fair order of queued work."""

    def __init__(self, accounts: Any, *, capacity: SchedulerCapacity, quota: SchedulerQuota,
                 active_requests: ActiveRequests) -> None:
        self.accounts = accounts
        self.capacity = capacity
        self.quota = quota
        self.active_requests = active_requests

    def admission_snapshot(self, connection, requests, *, now=None):
        """Shared inputs for claim, a detailed queue view and batched states."""
        now = time.time() if now is None else now
        providers = {str(request.get("provider") or "") for request in requests}
        # Claims and replacements use the same account key. Legacy requests
        # without a resolved route may still reach any account of this provider.
        from .account_registrations import registrations
        rows = registrations()
        routes = {p: {} for p in ("codex", "claude")}
        for row in rows:
            if row["provider"] in routes:
                route = row["route_id"]
                routes[row["provider"]].update({route: route, row["account_id"]: route})
        def lock_keys(provider, raw):
            if provider not in routes:
                return ()
            route = routes[provider].get(raw)
            return tuple(provider + "@" + r for r in ((route,) if route else set(routes[provider].values())))
        request_routes = {(r.get("provider"), (r.get("session") or {}).get("backend_route_id")) for r in requests}
        request_locks = {key: lock_keys(*key) for key in request_routes}
        keys = providers.union(*(request_locks.values()))
        updating = keys - admitting_providers(connection, keys)
        active_counts = defaultdict(int)
        active_bindings = set()
        for _, request in self.active_requests.scheduling_requests(connection):
            active_counts[self.capacity.capacity_key(request)] += 1
            binding = str((request.get("session") or {}).get("binding_id") or "")
            if binding:
                active_bindings.add(binding)
        capacities = {self.capacity.capacity_key(request) for request in requests}
        bindings = {str((request.get("session") or {}).get("binding_id") or "") for request in requests}
        settings = capacity_settings(connection)
        defaults = self.capacity.default_capacity_limits
        limits = {key: int(settings[key]["limit_value"]) if key in settings else defaults.get(key, self.capacity.max_concurrency) for key in capacities}
        dispatch = {row["capacity_key"]: {name: float(row[name]) if name == "interval_seconds" else epoch_seconds(row[name]) for name in ("last_dispatched_at", "next_dispatch_at", "interval_seconds")} for row in connection.execute(
            "SELECT * FROM capacity_dispatch_state WHERE capacity_key=ANY(%s)", (list(capacities),),
        ).fetchall()}
        quota_keys = capacities & self.quota.quota_capacity_keys if self.quota.quota_reserve_enabled else set()
        quotas, overrides = self.quota.quota_states(connection, quota_keys, bindings, now=now)
        disabled = {row["account_id"] for row in rows if not row["enabled"]}
        return {"now": now, "active_counts": active_counts, "active_bindings": active_bindings,
                "limits": limits, "dispatch": dispatch, "quotas": quotas, "overrides": overrides,
                "disabled_accounts": disabled, "updating_providers": updating,
                "updating_routes": {key for key, locks in request_locks.items() if updating.intersection(locks)}}

    def admission_reason(self, request, available_at, admission, *, checkpoint):
        interrupt_only = isinstance(checkpoint.get("abandoned"), dict)
        if (request.get("provider") in admission.get("updating_providers", set())
                or (request.get("provider"), (request.get("session") or {}).get("backend_route_id"))
                in admission.get("updating_routes", set())):
            return "runtime_update"
        account = self.accounts.for_request(request)
        if not interrupt_only and account and account.account_id in admission.get("disabled_accounts", set()):
            return "account_disabled"
        capacity = self.capacity.capacity_key(request)
        binding = str((request.get("session") or {}).get("binding_id") or "")
        paused = admission["quotas"].get(capacity, {}).get("automatic_paused", False)
        continuing = (
            paused and bool(checkpoint.get("provider_completed") or checkpoint.get("turn_id"))
            and checkpoint_resumable(checkpoint, request)
        )
        return _queue_reason(
            paused=paused and not (interrupt_only or continuing or self.quota_override_allows(request, account, binding, admission)),
            deferred=float(available_at) > admission["now"],
            capacity=interrupt_only or admission["limits"][capacity] > admission["active_counts"][capacity],
            dispatch_wait=not interrupt_only and admission["dispatch"].get(capacity, {}).get("next_dispatch_at", 0) > admission["now"],
            binding_busy=binding in admission["active_bindings"],
        )

    @staticmethod
    def quota_override_allows(request, account, binding, admission):
        from .account_session_credits import override_allows
        return override_allows(admission["overrides"], binding, account.account_id if account else "",
                               request.get("execution_id", ""))

    @staticmethod
    def fair_queue_order(
        connection: Any,
        rows: list[Any],
    ) -> list[Any]:
        """Round-robin queued work across actors while preserving priority/FIFO."""
        if not rows:
            return []
        last_dispatch = {
            (int(row["priority"]), str(row["actor"])): (epoch_seconds(row["last_dispatched_at"]) or 0.0)
            for row in connection.execute(
                """
                SELECT priority, actor, last_dispatched_at
                FROM execution_actor_dispatch_state
                """
            ).fetchall()
        }
        pending: dict[int, dict[str, deque[Any]]] = defaultdict(
            lambda: defaultdict(deque)
        )
        for row in rows:
            pending[int(row["priority"])][str(row["actor"])].append(row)

        ordered: list[Any] = []
        virtual_dispatch = max(last_dispatch.values(), default=0.0)
        for priority in sorted(pending, reverse=True):
            actor_queues = pending[priority]
            while actor_queues:
                actor = min(
                    actor_queues,
                    key=lambda candidate: (
                        (priority, candidate) in last_dispatch,
                        last_dispatch.get((priority, candidate), 0.0),
                        str(actor_queues[candidate][0]["created_at"]),
                        candidate,
                    ),
                )
                ordered.append(actor_queues[actor].popleft())
                virtual_dispatch += 1.0
                last_dispatch[(priority, actor)] = virtual_dispatch
                if not actor_queues[actor]:
                    del actor_queues[actor]
        return ordered

    def queued_execution_state(
        self,
        connection: Any,
        row: Any,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if str(row["status"]) != "queued":
            return {}
        request = (
            payload.get("request")
            if isinstance(payload.get("request"), dict)
            else {}
        )
        capacity_key = self.capacity.capacity_key(request)
        admission = self.admission_snapshot(connection, [request])
        capacity_limit = admission["limits"][capacity_key]
        active_capacity_count = admission["active_counts"][capacity_key]
        active_binding_ids = admission["active_bindings"]

        queue_position = 0
        now_epoch = admission["now"]
        queued_candidates = connection.execute(
            "\n            SELECT execution_id, actor, priority, request_json, created_at\n            FROM executions\n            WHERE status = 'queued'\n              AND cancel_requested = '0'\n              AND available_at <= %s\n            ORDER BY priority DESC, created_at ASC\n            ",
            (instant(now_epoch),),
        ).fetchall()
        eligible_candidates: list[Any] = []
        for candidate in queued_candidates:
            candidate_request = json_object(candidate["request_json"])
            candidate_session = (
                candidate_request.get("session")
                if isinstance(candidate_request.get("session"), dict)
                else {}
            )
            candidate_binding_id = str(
                candidate_session.get("binding_id") or ""
            )
            if (
                candidate_binding_id
                and candidate_binding_id in active_binding_ids
            ):
                continue
            eligible_candidates.append(candidate)
        for candidate in self.fair_queue_order(
            connection,
            eligible_candidates,
        ):
            candidate_request = json_object(candidate["request_json"])
            if self.capacity.capacity_key(candidate_request) != capacity_key:
                continue
            queue_position += 1
            if str(candidate["execution_id"]) == str(row["execution_id"]):
                break

        dispatch_state = admission["dispatch"].get(capacity_key, {
            "last_dispatched_at": 0.0, "next_dispatch_at": 0.0, "interval_seconds": 0.0,
        })
        dispatch_interval_remaining_seconds = max(
            0.0,
            dispatch_state["next_dispatch_at"] - now_epoch,
        )
        retry_after_remaining_seconds = max(
            0.0,
            (epoch_seconds(row["available_at"]) or 0.0) - now_epoch,
        )
        reason = self.admission_reason(
            request, epoch_seconds(row["available_at"]), admission, checkpoint=json_object(row["checkpoint_json"]),
        )

        return {
            "queue_reason": reason,
            "quota_reserve": admission["quotas"].get(capacity_key, {}),
            "queue_position": queue_position,
            "capacity_key": capacity_key,
            "capacity_limit": capacity_limit,
            "active_capacity_count": active_capacity_count,
            "last_dispatched_at": dispatch_state["last_dispatched_at"],
            "next_dispatch_at": dispatch_state["next_dispatch_at"],
            "dispatch_interval_seconds": dispatch_state[
                "interval_seconds"
            ],
            "dispatch_interval_remaining_seconds": (
                dispatch_interval_remaining_seconds
            ),
            "retry_after_remaining_seconds": (
                retry_after_remaining_seconds
            ),
        }
