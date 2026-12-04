from __future__ import annotations

import copy
import logging
import time
from typing import Any, Callable, Mapping, cast

from .contracts import (
    TERMINAL_STATUSES,
    ExecutionInputControl,
    ExecutionTurnSettingsControl,
    ExecutionRequest,
    ExecutionServiceHealth,
    ExecutionSnapshot,
)
from .transport import (
    CONTROL_REQUEST_TIMEOUT_SECONDS,
    ExecutionServiceClient,
    ExecutionServiceUnavailable,
    ExecutionResponseUnknown,
)
from management_portal.execution.activity_path import (
    execution_activity_path,
)


LOGGER = logging.getLogger(__name__)
_CANCELLATION_CHECK_SECONDS = 0.25


class ExecutionWaitTimeout(TimeoutError):
    """This observer exhausted its budget, not the durable execution lifetime."""

    def __init__(
        self, execution_id: str, *, snapshot: Mapping[str, Any] | None = None,
        after_sequence: int = 0, control_plane_error: str = "",
    ) -> None:
        self.execution_id = execution_id
        self.snapshot = copy.deepcopy(dict(snapshot or {}))
        self.after_sequence = after_sequence
        self.control_plane_error = control_plane_error
        suffix = f"; last control-plane error: {control_plane_error}" if control_plane_error else ""
        super().__init__(f"ExecutionService observation budget exhausted for {execution_id}{suffix}")


def _terminal_without_result(snapshot: Mapping[str, Any]) -> bool:
    """A terminal snapshot whose ExecutionResult does not carry the same status."""

    status = str(snapshot.get("status") or "").strip().lower()
    if status not in TERMINAL_STATUSES:
        return False
    result = (
        snapshot.get("result")
        if isinstance(snapshot.get("result"), Mapping)
        else {}
    )
    return str(result.get("status") or "").strip().lower() != status



def _execution_activity_signature(execution_id: str) -> tuple[int, int] | None:
    """Identity and length of an Execution's activity log, or None when absent."""
    path = execution_activity_path(execution_id)
    if path is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_size


def _pause_before_retry(deadline: float | None) -> None:
    retry_delay = 0.25
    if deadline is not None:
        retry_delay = min(retry_delay, max(0.0, deadline - time.monotonic()))
    if retry_delay > 0:
        time.sleep(retry_delay)


class _ExecutionObservation:
    """One waiter's cursor over an Execution and what it last projected."""

    def __init__(self, execution_id: str, after_sequence: int) -> None:
        self.execution_id = execution_id
        self.after_sequence = max(0, int(after_sequence))
        self.after_updated_at = ""
        self.snapshot: dict[str, Any] = {}
        self._projected: dict[str, Any] | None = None
        self._activity_signature: tuple[int, int] | None = None

    def wait_params(self, actor: str, wait_seconds: float) -> dict[str, Any]:
        return {
            "execution_id": str(self.execution_id or ""),
            "actor": str(actor or ""),
            "after_sequence": self.after_sequence,
            "after_updated_at": self.after_updated_at,
            "timeout_seconds": wait_seconds,
            "include_events": True,
            "include_result": True,
            "quiet_reply": True,
        }

    def deliver(
        self,
        snapshot: dict[str, Any],
        *,
        on_events: Callable[[list[dict[str, Any]]], None] | None,
        on_snapshot: Callable[[dict[str, Any]], bool | None] | None,
    ) -> None:
        """Hand a settled snapshot's new events and changes to the observer."""

        self.snapshot = snapshot
        events = [
            dict(item)
            for item in snapshot.get("events") or []
            if isinstance(item, dict)
        ]
        if events:
            self.after_sequence = max(
                self.after_sequence,
                max(int(item.get("sequence") or 0) for item in events),
            )
            if on_events is not None:
                on_events(events)
        self._project(snapshot, events, on_snapshot)
        self.after_updated_at = str(
            (snapshot.get("scheduler") or {}).get("updated_at")
            or self.after_updated_at
        )

    def _project(
        self,
        snapshot: dict[str, Any],
        events: list[dict[str, Any]],
        on_snapshot: Callable[[dict[str, Any]], bool | None] | None,
    ) -> None:
        projected = {key: value for key, value in snapshot.items() if key != "events"}
        # A Provider activity (for example "Command started") is appended to
        # the shared activity log and announced only to the ExecutionService
        # the Worker reports to; Dev and Release share PostgreSQL, not memory.
        # A quiet tool changes neither events nor the row, so the growing log
        # itself is a change worth projecting.
        activity_signature = _execution_activity_signature(self.execution_id)
        if on_snapshot is None or not (
            events
            or projected != self._projected
            or activity_signature != self._activity_signature
        ):
            return
        observed = copy.deepcopy(projected)
        if on_snapshot(dict(snapshot)) is not False:
            self._projected = observed
            self._activity_signature = activity_signature


class ExecutionService:
    """Business-facing facade for generic AI execution requests."""

    def __init__(
        self,
        *,
        client: ExecutionServiceClient | None = None,
    ) -> None:
        self.client = client or ExecutionServiceClient()

    def health(self) -> ExecutionServiceHealth:
        return cast(ExecutionServiceHealth, self.client.health())

    def runtime_catalog(self, account_id: str = "", *, backend: str = "", include_backends: bool = False) -> dict[str, Any]:
        result = self.client.request("runtime.catalog", {"account_id": account_id, "backend": backend, "include_backends": include_backends})
        return result if isinstance(result, dict) else {}

    def account_usage(self) -> dict[str, Any]:
        return self.client.request("accounts.usage", {})

    def accounts(self, *, force_refresh: bool = False, include_read_facts: bool = False, manual_quota: bool = False) -> dict[str, Any]:
        params = {"force_refresh": force_refresh}
        if manual_quota:
            params["manual_quota"] = True
        if include_read_facts:
            params["include_read_facts"] = True
        return self.client.request("accounts.list", params)

    def resolve_account(self, provider: str, backend_route_id: str = "", *, runtime_options=None,
                        allow_unassigned: bool = False) -> dict[str, Any]:
        return self.client.request("accounts.resolve", {"provider": provider, "backend_route_id": backend_route_id,
            "runtime_options": runtime_options or {}, "allow_unassigned": allow_unassigned})

    def configure_account_scheduler(
        self,
        account_id: str,
        max_concurrency: int | None,
        dispatch_interval_min_seconds: float,
        dispatch_interval_max_seconds: float,
        *,
        actor: str,
        close_threshold: dict[str, Any] | None = None,
        allow_credits: bool | None = None,
    ) -> dict[str, Any]:
        result = self.client.request(
            "scheduler.capacity.configure",
            {
                "account_id": str(account_id or "").strip(),
                **({"max_concurrency": max_concurrency} if max_concurrency is not None else {}),
                "dispatch_interval_min_seconds": float(
                    dispatch_interval_min_seconds
                ),
                "dispatch_interval_max_seconds": float(
                    dispatch_interval_max_seconds
                ),
                "actor": str(actor or "").strip(),
                **({"close_threshold": close_threshold} if close_threshold is not None else {}),
                **({"allow_credits": allow_credits} if allow_credits is not None else {}),
            },
        )
        return result if isinstance(result, dict) else {}

    def submit(self, request: ExecutionRequest) -> dict[str, Any]:
        request.validate()
        while True:
            try:
                result = self.client.request(
                    "execution.submit",
                    request.to_payload(),
                )
                return result if isinstance(result, dict) else {}
            except (ExecutionServiceUnavailable, ExecutionResponseUnknown):
                # Submission is idempotent on execution_id. A rolling socket
                # replacement must keep waiting for the same durable request.
                time.sleep(0.25)

    def configure_binding_quota_overrides(self, policies: list[dict[str, Any]]) -> dict[str, Any]:
        return self.client.request(
            "scheduler.quota_overrides.configure", {"policies": policies},
            retry_on_unavailable=False,
        )

    def binding_quota_states(self, bindings: Mapping[str, str]) -> dict[str, Any]:
        # Optional live projection: never wait through a service restart or
        # observe a peer instance's scheduling policy.
        return self.client.request("scheduler.quota_states", {"bindings": dict(bindings)},
                                   timeout=3.0, restart_wait=0.0, retry_on_unavailable=False)

    def forget_binding_quota_overrides(self, binding_ids: list[str]) -> dict[str, Any]:
        return self.client.request(
            "scheduler.quota_overrides.forget", {"binding_ids": binding_ids},
            retry_on_unavailable=False,
        )


    def resume(
        self,
        execution_id: str,
        *,
        actor: str,
        correlation_id: str = "",
        service_type: str = "",
        provider: str = "",
    ) -> dict[str, Any]:
        """Validate and return a previously submitted execution."""
        snapshot = self.status(execution_id, actor=actor)
        scheduler = (
            snapshot.get("scheduler")
            if isinstance(snapshot.get("scheduler"), dict)
            else {}
        )
        if (
            correlation_id
            and str(scheduler.get("correlation_id") or "") != correlation_id
        ):
            raise ValueError("execution correlation does not match the request")
        expected_capability = (
            f"{service_type}:{provider}"
            if service_type == "agent_session" and provider
            else service_type
        )
        if (
            expected_capability
            and str(scheduler.get("capability") or "") != expected_capability
        ):
            raise ValueError("execution capability does not match the request")
        return snapshot

    def tool_observations(self, resident_id: str, *, actor: str) -> list[dict]:
        result = self.client.request("execution.tool_observations", {"resident_id": resident_id, "actor": actor},
                                     timeout=1.0, restart_wait=0.0, retry_on_unavailable=False)
        return result["observations"]

    def generation_source(self, execution_id: str, *, actor: str) -> dict[str, Any]:
        """Safe historical model/account projection for a readable Resident."""
        return self.client.request("execution.generation_source", {"execution_id": execution_id, "actor": actor})

    def input_diagnostics(
        self, *, actor: str, resident_id: str, message_id: str,
    ) -> dict[str, Any]:
        """Read lifecycle metadata for one authorized, durably admitted input."""
        return self.client.request("execution.input_diagnostics", {
            "actor": actor,
            "resident_id": resident_id, "message_id": message_id,
        })

    def record(self, execution_id: str, *, actor: str) -> dict[str, Any]:
        """Read durable execution semantics and input references, including after queue retention."""
        return self.client.request("execution.record", {"execution_id": execution_id, "actor": actor})

    def status(
        self,
        execution_id: str,
        *,
        actor: str = "",
        after_sequence: int = 0,
        include_events: bool = True,
        include_result: bool = True,
    ) -> ExecutionSnapshot:
        result = self.client.request(
            "execution.status",
            {
                "execution_id": str(execution_id or ""),
                "actor": str(actor or ""),
                "after_sequence": max(0, int(after_sequence)),
                "include_events": bool(include_events),
                "include_result": bool(include_result),
            },
        )
        return cast(
            ExecutionSnapshot,
            result if isinstance(result, dict) else {},
        )

    def states(self, executions: Mapping[str, str]) -> dict[str, Any]:
        """Small scheduler observations for the business owner's current turns."""
        return self.client.request("execution.states", {"executions": dict(executions)},
                                   timeout=1.0, restart_wait=0.0, retry_on_unavailable=False)


    def withdraw_unstarted(self, execution_id: str, *, actor: str, binding_id: str,
                           operation_id: str, replacement_execution_id: str, performed_by: str) -> dict[str, Any]:
        return self.client.request("execution.unstarted.withdraw", {
            "execution_id": execution_id, "actor": actor, "binding_id": binding_id,
            "operation_id": operation_id, "replacement_execution_id": replacement_execution_id,
            "performed_by": performed_by,
        }, timeout=CONTROL_REQUEST_TIMEOUT_SECONDS)

    def cancel(
        self,
        execution_id: str,
        *,
        actor: str,
        reason: str = "",
        performed_by: str = "",
        queued_only: bool = False,
    ) -> dict[str, Any]:
        result = self.client.request(
            "execution.cancel",
            {
                "execution_id": str(execution_id or ""),
                "actor": str(actor or ""),
                "reason": str(reason or ""),
                "performed_by": str(performed_by or actor),
                **({"queued_only": True} if queued_only else {}),
            },
            timeout=CONTROL_REQUEST_TIMEOUT_SECONDS,
        )
        return result if isinstance(result, dict) else {}

    def append_input(
        self,
        execution_id: str,
        *,
        actor: str,
        input: list[dict[str, Any]],
        expected_turn_id: str = "",
        control_id: str = "",
        source_segment_id: str = "",
    ) -> dict[str, Any]:
        control = ExecutionInputControl.new(
            execution_id=execution_id,
            actor=actor,
            input=input,
            expected_turn_id=expected_turn_id,
            control_id=control_id,
            source_segment_id=source_segment_id,
        )
        result = self.client.request(
            "execution.input.append",
            control.to_payload(),
        )
        return result if isinstance(result, dict) else {}

    def update_turn_settings(
        self,
        execution_id: str,
        *,
        actor: str,
        service_tier: str,
        expected_turn_id: str = "",
        control_id: str = "",
    ) -> dict[str, Any]:
        control = ExecutionTurnSettingsControl.new(
            execution_id=execution_id,
            actor=actor,
            settings={"service_tier": str(service_tier or "")},
            expected_turn_id=expected_turn_id,
            control_id=control_id,
        )
        result = self.client.request(
            "execution.turn_settings.update",
            control.to_payload(),
        )
        return result if isinstance(result, dict) else {}

    def input_control(self, control_id: str, *, agent_id: str) -> dict[str, Any] | None:
        result = self.client.request("execution.input.get", {
            "control_id": control_id, "agent_id": agent_id,
        })
        return result if isinstance(result, dict) else None

    def set_priority(
        self,
        execution_id: str,
        *,
        actor: str,
        priority: int,
        performed_by: str = "",
    ) -> dict[str, Any]:
        result = self.client.request(
            "execution.priority",
            {
                "execution_id": str(execution_id or ""),
                "actor": str(actor or ""),
                "priority": int(priority),
                "performed_by": str(performed_by or actor),
            },
        )
        return result if isinstance(result, dict) else {}

    def reassign_queued_route(
        self,
        execution_id: str,
        *,
        actor: str,
        backend_route_id: str,
        performed_by: str = "",
    ) -> dict[str, Any]:
        result = self.client.request(
            "execution.route.reassign",
            {
                "execution_id": str(execution_id or ""),
                "actor": str(actor or ""),
                "backend_route_id": str(backend_route_id or ""),
                "performed_by": str(performed_by or actor),
            },
        )
        return result if isinstance(result, dict) else {}

    def wait(
        self,
        execution_id: str,
        *,
        actor: str,
        after_sequence: int = 0,
        timeout_seconds: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        cancellation_check_seconds: float | None = None,
        on_events: Callable[[list[dict[str, Any]]], None] | None = None,
        on_snapshot: Callable[[dict[str, Any]], bool | None] | None = None,
    ) -> dict[str, Any]:
        """Observe a durable execution; only explicit cancellation sends Stop."""
        deadline = (
            time.monotonic() + max(0.1, float(timeout_seconds))
            if timeout_seconds is not None
            else None
        )
        observation = _ExecutionObservation(execution_id, after_sequence)
        cancel_sent = False
        next_cancel_check = 0.0
        last_control_plane_error = ""
        while deadline is None or time.monotonic() < deadline:
            remaining = (
                max(0.1, deadline - time.monotonic())
                if deadline is not None
                else 30.0
            )
            wait_seconds = min(30.0, remaining)
            try:
                if not cancel_sent and cancellation_requested is not None:
                    # Callers with direct Stop delivery check only to recover a
                    # lost notification, even when a busy turn produces events.
                    now = time.monotonic()
                    if cancellation_check_seconds is None or now >= next_cancel_check:
                        if cancellation_requested():
                            self.cancel(execution_id, actor=actor, reason="execution cancelled by caller")
                            cancel_sent = True
                        else:
                            next_cancel_check = now + max(0.1, cancellation_check_seconds or _CANCELLATION_CHECK_SECONDS)
                    if not cancel_sent:
                        wait_seconds = min(wait_seconds, max(0.1, next_cancel_check - now))
                reply = self.client.request(
                    "execution.wait",
                    observation.wait_params(actor, wait_seconds),
                    timeout=wait_seconds + 6,
                )
                last_control_plane_error = ""
            except (ExecutionServiceUnavailable, ExecutionResponseUnknown) as exc:
                # ExecutionService is the durable control plane. A socket
                # replacement does not say anything about the Worker or model
                # turn, so preserve the same execution identity and cursor
                # until the service is reachable again.
                last_control_plane_error = str(exc)
                _pause_before_retry(deadline)
                continue
            snapshot = self._settled_snapshot(
                execution_id, actor, observation,
                reply if isinstance(reply, dict) else {},
            )
            observation.deliver(snapshot, on_events=on_events, on_snapshot=on_snapshot)
            if str(snapshot.get("status") or "") in TERMINAL_STATUSES:
                return snapshot
        if deadline is None:
            raise RuntimeError("unreachable execution wait state")
        raise ExecutionWaitTimeout(
            execution_id, snapshot=observation.snapshot,
            after_sequence=observation.after_sequence,
            control_plane_error=last_control_plane_error,
        )

    def _settled_snapshot(
        self,
        execution_id: str,
        actor: str,
        observation: _ExecutionObservation,
        reply: dict[str, Any],
    ) -> dict[str, Any]:
        """The full snapshot a wait reply stands for, terminal only with its result."""

        def canonical() -> dict[str, Any]:
            return dict(self.status(
                execution_id,
                actor=actor,
                after_sequence=observation.after_sequence,
                include_events=True,
                include_result=True,
            ))

        snapshot = reply
        if reply.get("unchanged") is True:
            # Nothing changed since the last full snapshot; its events were
            # already handled.
            snapshot = (
                {**observation.snapshot, "events": []}
                if observation.snapshot
                else canonical()
            )
        if not _terminal_without_result(snapshot):
            return snapshot
        # A business waiter may overlap another process finishing and
        # acknowledging the same job.  Do not project an incomplete terminal
        # observation: confirm against the canonical row so a stale terminal
        # projection cannot end a live Execution.
        snapshot = canonical()
        if _terminal_without_result(snapshot):
            raise RuntimeError(
                "ExecutionService returned a terminal state without "
                "its matching ExecutionResult"
            )
        return snapshot

    def acknowledge(self, execution_id: str, *, actor: str) -> dict[str, Any]:
        result = self.client.request(
            "execution.acknowledge",
            {
                "execution_id": str(execution_id or ""),
                "actor": str(actor or ""),
            },
        )
        return result if isinstance(result, dict) else {}


    def token_usage(
        self,
        *,
        start_hour: str,
        end_hour: str,
        provider: str = "codex",
        include_accounts: bool = False,
    ) -> dict[str, Any]:
        result = self.client.request(
            "execution.token_usage",
            {
                "start_hour": str(start_hour or ""),
                "end_hour": str(end_hour or ""),
                "provider": str(provider or ""),
                "include_accounts": include_accounts,
            },
        )
        return dict(result or {}) if isinstance(result, dict) else {}


def get_execution_service() -> ExecutionService:
    return ExecutionService()


