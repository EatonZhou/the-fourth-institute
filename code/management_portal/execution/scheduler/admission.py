"""Admission: whether queued work may be claimed now, and in which fair order."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any

from management_common.database.time import epoch_seconds, instant

from ..contracts import execution_timestamp
from .capacity import ActiveRequests, SchedulerCapacity, capacity_settings, is_session_release, record_dispatch_row
from .rows import SCHEDULING_REQUEST_SQL, json_object
from ..providers.activation import admitting_providers


def _requires_resident_login(request: dict[str, Any]) -> bool:
    # Releasing an old binding makes no model call, even after logout.
    binding = str((request.get("session") or {}).get("binding_id") or "")
    return binding.startswith("resident:") and not is_session_release(request)


def pending_bindings(connection, binding_id: str = "") -> set[str]:
    """A deferred Provider binding occupies its session, but no account slot."""
    query = ("SELECT request_json->'session'->>'binding_id' AS binding_id FROM executions "
             "WHERE result_json->>'session_binding'='pending'")
    if binding_id:
        query += " AND request_json->'session'->>'binding_id'=%s"
    rows = connection.execute(query, (binding_id,) if binding_id else ()).fetchall()
    return {row["binding_id"] for row in rows if row["binding_id"]}


def _queue_reason(*, deferred, capacity, dispatch_wait, binding_busy):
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

    def __init__(self, accounts: Any, *, capacity: SchedulerCapacity,
                 active_requests: ActiveRequests) -> None:
        self.accounts = accounts
        self.capacity = capacity
        self.active_requests = active_requests

    def admission_snapshot(self, connection, requests, *, now=None):
        """Shared inputs for claim, a detailed queue view and batched states."""
        now = time.time() if now is None else now
        providers = {str(request.get("provider") or "") for request in requests}
        # Claims and replacements use the same account key. Legacy requests
        # without a resolved route may still reach any account of this provider.
        from ..accounts.registrations import registrations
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
        active_bindings.update(pending_bindings(connection))
        capacities = {self.capacity.capacity_key(request) for request in requests}
        settings = capacity_settings(connection)
        defaults = self.capacity.default_capacity_limits
        limits = {key: int(settings[key]["limit_value"]) if key in settings else defaults.get(key, self.capacity.max_concurrency) for key in capacities}
        dispatch = {row["capacity_key"]: {name: float(row[name]) if name == "interval_seconds" else epoch_seconds(row[name]) for name in ("last_dispatched_at", "next_dispatch_at", "interval_seconds")} for row in connection.execute(
            "SELECT * FROM capacity_dispatch_state WHERE capacity_key=ANY(%s)", (list(capacities),),
        ).fetchall()}
        disabled = {row["account_id"] for row in rows if not row["enabled"]}
        binding_accounts = {
            account.account_id for request in requests
            if _requires_resident_login(request)
            if (account := self.accounts.for_request(request)) is not None
        }
        login_ids = {row["account_id"] for row in rows if row.get("kind") == "subscription_login"} & binding_accounts
        from ..accounts.login_store import login_store
        login = login_store().login_states(login_ids) if login_ids else {}
        return {"now": now, "active_counts": active_counts, "active_bindings": active_bindings,
                "limits": limits, "dispatch": dispatch,
                "disabled_accounts": disabled, "account_login": login, "updating_providers": updating,
                "updating_routes": {key for key, locks in request_locks.items() if updating.intersection(locks)}}

    def admission_reason(self, request, available_at, admission, *, checkpoint):
        interrupt_only = isinstance(checkpoint.get("abandoned"), dict)
        if (request.get("provider") in admission.get("updating_providers", set())
                or (request.get("provider"), (request.get("session") or {}).get("backend_route_id"))
                in admission.get("updating_routes", set())):
            return "runtime_update"
        account = self.accounts.for_request(request)
        binding = str((request.get("session") or {}).get("binding_id") or "")
        if not interrupt_only and account and account.account_id in admission.get("disabled_accounts", set()):
            return "account_disabled"
        if not interrupt_only and account and _requires_resident_login(request):
            login = admission.get("account_login", {}).get(account.account_id)
            if login in {"login_expired", "logged_out"}:
                return login
        capacity = self.capacity.capacity_key(request)
        return _queue_reason(
            deferred=float(available_at) > admission["now"],
            capacity=interrupt_only or admission["limits"][capacity] > admission["active_counts"][capacity],
            dispatch_wait=not interrupt_only and admission["dispatch"].get(capacity, {}).get("next_dispatch_at", 0) > admission["now"],
            binding_busy=binding in admission["active_bindings"],
        )

    @staticmethod
    def fair_queue_order(
        connection: Any,
        rows: list[Any],
    ) -> list[Any]:
        """Round-robin queued work across actors while preserving priority/FIFO."""
        if len(rows) < 2:
            return list(rows)
        pending: dict[int, dict[str, deque[Any]]] = defaultdict(
            lambda: defaultdict(deque)
        )
        for row in rows:
            pending[int(row["priority"])][str(row["actor"])].append(row)

        actors = {actor for queues in pending.values() for actor in queues}
        last_dispatch = {
            (int(row["priority"]), str(row["actor"])): (epoch_seconds(row["last_dispatched_at"]) or 0.0)
            for row in connection.execute(
                "SELECT priority, actor, last_dispatched_at FROM execution_actor_dispatch_state "
                "WHERE priority = ANY(%s) AND actor = ANY(%s)",
                (list(pending), list(actors)),
            ).fetchall()
        }
        ordered: list[Any] = []
        for priority in sorted(pending, reverse=True):
            queues = pending[priority]
            # After dispatch an actor is newer than every actor still waiting.
            rotation = deque(sorted(queues, key=lambda actor: (
                (priority, actor) in last_dispatch,
                last_dispatch.get((priority, actor), 0.0),
                str(queues[actor][0]["created_at"]),
                actor,
            )))
            while rotation:
                actor = rotation.popleft()
                ordered.append(queues[actor].popleft())
                if queues[actor]:
                    rotation.append(actor)
        return ordered

    def _queue_position(self, connection, execution_id, capacity_key, admission) -> int:
        """Rank only comparable work. A task claimed during the read has no position."""
        rows = connection.execute(
            f"""SELECT execution_id, actor, priority, {SCHEDULING_REQUEST_SQL} AS scheduling_request, created_at
                FROM executions
                WHERE status = 'queued' AND cancel_requested = '0' AND available_at <= %s
                ORDER BY priority DESC, created_at ASC""",
            (instant(admission["now"]),),
        ).fetchall()
        comparable = [
            row for row in rows
            if (row["scheduling_request"].get("session") or {}).get("binding_id") not in admission["active_bindings"]
        ]
        position = 0
        for candidate in self.fair_queue_order(connection, comparable):
            if self.capacity.capacity_key(candidate["scheduling_request"]) != capacity_key:
                continue
            position += 1
            if candidate["execution_id"] == execution_id:
                return position
        return 0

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
        available_at = epoch_seconds(row["available_at"]) or 0.0
        now_epoch = admission["now"]
        binding = (request.get("session") or {}).get("binding_id")
        queue_position = 0
        if not row["cancel_requested"] and available_at <= now_epoch and binding not in admission["active_bindings"]:
            queue_position = self._queue_position(connection, row["execution_id"], capacity_key, admission)

        dispatch_state = admission["dispatch"].get(capacity_key, {
            "last_dispatched_at": 0.0, "next_dispatch_at": 0.0, "interval_seconds": 0.0,
        })
        dispatch_interval_remaining_seconds = max(
            0.0,
            dispatch_state["next_dispatch_at"] - now_epoch,
        )
        retry_after_remaining_seconds = max(
            0.0,
            available_at - now_epoch,
        )
        reason = self.admission_reason(
            request, available_at, admission, checkpoint=json_object(row["checkpoint_json"]),
        )

        return {
            "queue_reason": reason,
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
