"""ExecutionService RPC methods: one handler per wire method, looked up by name.

A handler takes the ExecutionServiceServer and the request params and returns
the reply's result.  Business owners call the ``execution.*`` methods; Workers
call the ``scheduler.*`` methods with their claim.
"""
from __future__ import annotations

import logging
from typing import Any, Callable
from functools import partial

from .agent_data_contract import CHAT_READS, COMMANDS, MESSAGE_PAIR_READS, CodexHistoryBudgetExceeded

from management_common.account_concurrency import MAX_ACCOUNT_CONCURRENCY, MIN_ACCOUNT_CONCURRENCY
from management_common import society_rpc_client
from management_common.operation.errors import OperationError

from .providers import default_efforts as provider_default_efforts
from .activity_redaction import redact_sensitive_mapping
from .contracts import (
    ExecutionInputControl,
    ExecutionRequest,
    ExecutionResult,
    ExecutionServiceHealth,
    ExecutionTurnSettingsControl,
    turn_control_kind,
)
from management_portal.notifications import business_projection_subject

LOGGER = logging.getLogger(__name__)

EXECUTION_SERVICE_SCHEMA = "tfi.execution-service.v1"

RpcHandler = Callable[[Any, dict[str, Any]], Any]


def required(params: dict[str, Any], key: str) -> str:
    value = str(params.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _segment_ids(params: dict[str, Any]) -> list[str]:
    ids = params.get("segment_ids")
    if not isinstance(ids, list) or any(not isinstance(item, str) or not item.strip() for item in ids):
        raise ValueError("segment_ids must be a list of non-empty Segment identities")
    return ids


def agent_data_fork(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.fork_agent(
        source_agent_id=required(params, "source_agent_id"),
        target_agent_id=required(params, "target_agent_id"),
        segment_ids=_segment_ids(params),
        actor_ref=required(params, "actor"),
    )


def agent_data_fork_inheritance(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.fork_inheritance(
        required(params, "agent_id"), include_compaction=params.get("include_compaction") is True,
    )


def agent_data_initialization_context(server: Any, params: dict[str, Any]) -> Any:
    agent_id = required(params, "agent_id")
    facts = server.agent_data.initialization_session_fact(agent_id, required(params, "binding_id"))
    return {**facts, "segment_ids": server.agent_data.frozen_fork_segments(agent_id)}


def agent_data_frozen_fork_references(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.frozen_fork_references(required(params, "agent_id"))


def agent_data_promote_initialization(server: Any, params: dict[str, Any]) -> Any:
    source_binding = params.get("source_binding")
    if not isinstance(source_binding, dict):
        raise ValueError("source_binding must be an object")
    return server.agent_data.promote_initialization_session(
        agent_id=required(params, "agent_id"),
        candidate_agent_id=required(params, "candidate_agent_id"),
        binding_id=required(params, "binding_id"),
        prepared_binding_id=required(params, "prepared_binding_id"),
        source_binding=source_binding,
        segment_ids=_segment_ids(params),
        compaction_execution_id=required(params, "compaction_execution_id"),
        initialization_id=required(params, "initialization_id"),
        actor_ref=required(params, "actor"),
    )


def agent_data_initialization_execution(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.execution(required(params, "execution_id")) or {}


def agent_data_initialization_session_fact(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.initialization_session_fact(
        required(params, "agent_id"), required(params, "binding_id"),
    )


def agent_data_reset_context(server: Any, params: dict[str, Any]) -> Any:
    return server.agent_data.reset_provider_context(
        required(params, "agent_id"), reset_at=required(params, "reset_at"), actor_ref=required(params, "actor"),
    )


def agent_data_schema_marker(server: Any, _params: dict[str, Any]) -> str:
    return server.agent_data.health()["schema"]


_AGENT_DATA_CONTEXT_READS = frozenset({
    "agent_context_snapshot", "delivery_context_snapshot", "context_evidence_snapshot",
    "latest_provider_session_ref", "latest_context_compaction", "message_in_context",
    "provider_user_prompts", "message_provider_prompts",
})


def _agent_data_read(server: Any, params: dict[str, Any], allowed: frozenset[str], kind: str) -> Any:
    method = required(params, "method")
    if method not in allowed:
        raise ValueError(f"Unsupported AgentData {kind} read")
    args = params.get("args", [])
    kwargs = params.get("kwargs", {})
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise ValueError(f"AgentData {kind} read arguments must be a list and object")
    return getattr(server.agent_data, method)(*args, **kwargs)


def agent_data_chat_read(server: Any, params: dict[str, Any]) -> Any:
    method = required(params, "method")
    if method in MESSAGE_PAIR_READS:
        args = params.get("args")
        if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], list):
            raise ValueError("Message pair reads require an array of Resident/message pairs")
        if any(not isinstance(key, (list, tuple)) or len(key) != 2
               or not all(isinstance(part, str) for part in key) for key in args[0]):
            raise ValueError("Invalid Resident/message pair")
        positions = getattr(server.agent_data, method)([tuple(key) for key in args[0]])
        return [[agent, message, value] for (agent, message), value in positions.items()]
    return _agent_data_read(server, params, CHAT_READS, "Chat")


def agent_data_context_read(server: Any, params: dict[str, Any]) -> Any:
    return _agent_data_read(server, params, _AGENT_DATA_CONTEXT_READS, "context")


def _agent_command(method: str, server: Any, params: dict[str, Any]) -> Any:
    args = params.get("args", [])
    kwargs = params.get("kwargs", {})
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise ValueError("AgentData command arguments must be a list and object")
    return getattr(server.agent_data, method)(*args, **kwargs)


def validate_codex_start_history(server, params):
    from .providers.codex.history_delivery import validate_codex_start_history
    try:
        validate_codex_start_history(server.agent_data, **params)
    except CodexHistoryBudgetExceeded as exc:
        raise OperationError(str(exc), code=exc.error_code, http_status=400,
                             commit_state="not_committed", details=exc.error_details) from exc


def continuation_readiness(server, params):
    from .continuation_policy import continuation_readiness
    return continuation_readiness(**params)


def prepare_context_preservation(server, params):
    from .context.preservation import prepare_context_preservation
    return prepare_context_preservation(store=server.agent_data, **params)


def commit_context_preservation(server, params):
    from .context.preservation import commit_context_preservation
    return commit_context_preservation(params["prepared"], store=server.agent_data)


def _capabilities(params: dict[str, Any]) -> list[str]:
    return [str(item) for item in params.get("capabilities") or [] if str(item)]


def _bounded_timeout(params: dict[str, Any], *, default: float, maximum: float) -> float:
    return min(maximum, max(0.1, float(params.get("timeout_seconds") or default)))


def _claim(params: dict[str, Any]) -> dict[str, str]:
    """The Worker and claim that fence a ``scheduler.*`` write."""

    return {
        "worker_id": required(params, "worker_id"),
        "claim_token": required(params, "claim_token"),
    }


def _performed_by(params: dict[str, Any], actor: str) -> str:
    return str(params.get("performed_by") or actor)


def health(server: Any, params: dict[str, Any]) -> ExecutionServiceHealth:
    scheduler_health = server.scheduler.health()
    return {
        "ok": True,
        "schema": EXECUTION_SERVICE_SCHEMA,
        "instance": server.instance,
        "build_id": server.build_id,
        "scheduler": scheduler_health,
        "notifications": server.notification_publisher.health(),
        "agent_data": server.agent_data.health(),
    }


def account_usage(server: Any, params: dict[str, Any]) -> Any:
    return server.quota_monitor.usage_snapshot()


def list_accounts(server: Any, params: dict[str, Any]) -> Any:
    if params.get("force_refresh"):
        server.quota_monitor.request_refresh(manual_quota=params.get("manual_quota") is True)
    if params.get("include_read_facts"):
        facts = {}
        snapshot = server.quota_monitor.snapshot(account_facts=facts)
        return {**snapshot, "account_facts": facts}
    return server.quota_monitor.snapshot()


def resolve_account(server: Any, params: dict[str, Any]) -> Any:
    return server.accounts.configuration(
        required(params, "provider"),
        str(params.get("backend_route_id") or ""),
        params.get("runtime_options") or {},
        allow_unassigned=params.get("allow_unassigned") is True,
    )


def runtime_catalog(server: Any, params: dict[str, Any]) -> Any:
    catalog = server.accounts.runtime_catalog(
        str(params.get("account_id") or ""),
        backend=str(params.get("backend") or ""),
        include_backends=bool(params.get("include_backends")),
    )
    if catalog.get("backends"):
        from .accounts.selection import recommend_backend_routes
        try:
            samples = server.quota_monitor.snapshot()["accounts"]
        except Exception:  # The manual picker remains usable without monitor observations.
            LOGGER.warning("Account recommendations unavailable", exc_info=True)
            samples = []
        recommend_backend_routes(catalog["backends"], samples)
    try:
        return provider_default_efforts.apply(server.scheduler.changes, catalog)
    except Exception:  # noqa: BLE001 - the catalog stands without the observed defaults
        LOGGER.warning("Observed default efforts unavailable", exc_info=True)
        return catalog


def submit_execution(server: Any, params: dict[str, Any]) -> Any:
    request = ExecutionRequest.from_payload(params)
    return server.publish_change(
        server.scheduler.submit(request, prepare=server.preparation.prepare)
    )


def execution_states(server: Any, params: dict[str, Any]) -> Any:
    executions = params.get("executions")
    if not isinstance(executions, dict) or len(executions) > 500:
        raise ValueError("execution.states requires at most 500 execution/actor pairs")
    if not all(
        isinstance(key, str) and key and isinstance(actor, str) and actor
        for key, actor in executions.items()
    ):
        raise ValueError("execution.states requires execution and actor IDs")
    return server.scheduler.states(executions)


def execution_status(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = str(params.get("actor") or "")
    result = server.scheduler.snapshot(
        execution_id,
        after_sequence=int(params.get("after_sequence") or 0),
        include_events=bool(params.get("include_events", True)),
        include_result=bool(params.get("include_result", True)),
    )
    request = (
        result.get("request")
        if isinstance(result.get("request"), dict)
        else {}
    )
    if actor and str(
        request.get("actor") or result.get("actor") or ""
    ) != actor:
        raise KeyError(execution_id)
    return result


def execution_tool_observations(server, params):
    """Look up the latest admitted turn belonging to the authorized settings target."""
    from management_portal import permission_system
    from .execution_inputs import recent
    resident_id = required(params, "resident_id")
    actor = required(params, "actor")
    if not permission_system.allows(actor, "GetResidentSettings", {"resident_id": resident_id}):
        raise PermissionError("Resident settings access required")
    latest = recent(server.agent_data, resident_id, limit=1)
    return {"observations": server.scheduler.views.tool_observations(latest[0]["execution_id"], resident_id)
            if latest else []}


def execution_generation_source(server: Any, params: dict[str, Any]) -> Any:
    """A readable Resident's original invocation facts, without its prompt/output."""
    from management_portal import permission_system

    actor = required(params, "actor")
    execution_id = required(params, "execution_id")
    record = server.agent_data.execution(execution_id)
    if not record:
        raise KeyError(execution_id)
    resident_id = str(record.get("agent_id") or "")
    if not resident_id or not permission_system.allows(actor, "GetResident", {"resident_id": resident_id}):
        raise PermissionError("Execution source requires Resident read access")
    # Read in the execution owner after authorization; never impersonate its actor.
    snapshot = server.scheduler.snapshot(execution_id, include_events=False, include_result=True)
    request = snapshot.get("request") or {}
    if request and request.get("agent_id") != resident_id:
        raise ValueError("Execution request agent identity mismatch")
    result = snapshot.get("result") or {}
    usage = result.get("usage") or {}
    model = usage.get("model") or (request.get("runtime_options") or {}).get("model") or ""
    return {"execution_id": execution_id, "resident_id": resident_id,
        "provider": request.get("provider") or record.get("provider") or "",
        "account_id": result.get("backend_route_id") or (request.get("session") or {}).get("backend_route_id") or "",
        "model": model, "model_evidence": ("provider_reported" if usage.get("model") else "execution_request") if model else "",
        "created_at": (snapshot.get("scheduler") or {}).get("created_at") or record.get("created_at")}


def execution_input_diagnostics(server: Any, params: dict[str, Any]) -> Any:
    """Reauthorize the requester and bind metadata to an actually admitted input."""
    actor = required(params, "actor")
    resident_id = required(params, "resident_id")
    message_id = required(params, "message_id")
    if set(params) - {"actor", "resident_id", "message_id"}:
        raise ValueError("Input diagnostics accepts no execution selector")
    try:
        association = society_rpc_client.resolve_input_execution(
            actor=actor, resident_id=resident_id, message_id=message_id,
        )
    except OperationError as exc:
        reason = {"lineage.busy": "society_timeout", "lineage.unavailable": "society_unavailable"}.get(exc.code)
        if reason is None:
            raise
        association = {"available": False, "reason": reason}
    if not association.get("available"):
        return {"schema": "tfi.execution-input-diagnostics.v1", **association}
    resident_id = required(association, "resident_id")
    message_id = required(association, "message_id")
    execution_id = required(association, "execution_id")
    execution_input_id = required(association, "execution_input_id")
    record = server.agent_data.input_diagnostics(execution_id, agent_id=resident_id, message_id=execution_input_id)
    lifecycle = server.scheduler.input_diagnostics(execution_id, resident_id=resident_id)
    if lifecycle is None:
        lifecycle = {
            "source": "agent_data", "status": record.get("status") or "unknown",
            **{key: "unknown" for key in (
                "owner_worker_id", "lease_expires_at", "updated_at", "cancel_requested", "attempts",
            )},
            "recovery": {key: "unknown" for key in (
                "provider_started", "provider_completed", "resumable", "turn_id_recorded", "abandoned", "abandoned_status",
            )},
            "owner_worker": {"state": "unknown", "heartbeat_at": "unknown"},
            "native_turn_state": "unknown",
        }
        lifecycle["recovery"]["provider_recovery_state"] = {"phase": "unknown"}
    lifecycle.update({key: record.get(key) or "unknown" for key in ("created_at", "started_at", "finished_at")})
    lifecycle.update({key: record[key] for key in ("execution_submission", "provider_link")})
    return {"schema": "tfi.execution-input-diagnostics.v1", "available": True, "execution_id": execution_id,
            "resident_id": resident_id, "message_id": message_id, **lifecycle}


def execution_record(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = required(params, "actor")
    result = server.agent_data.execution(execution_id)
    if result is None or result["actor_ref"] != actor:
        raise KeyError(execution_id)
    return result


def execution_token_usage(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.token_usage(
        start_hour=required(params, "start_hour"),
        end_hour=required(params, "end_hour"),
        provider=required(params, "provider"),
        include_accounts=params.get("include_accounts") is True,
    )


def wait_for_execution(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = required(params, "actor")
    # The row's actor is the submitted request's actor. Reading only it
    # keeps each poll from parsing the whole request under the Scheduler lock.
    if server.scheduler.actor_of(execution_id) != actor:
        raise KeyError(execution_id)
    return server.scheduler.wait_for_change(
        execution_id,
        after_updated_at=str(params.get("after_updated_at") or ""),
        after_sequence=int(params.get("after_sequence") or 0),
        include_events=bool(params.get("include_events", True)),
        include_result=bool(params.get("include_result", True)),
        timeout_seconds=_bounded_timeout(params, default=30.0, maximum=60.0),
        quiet_reply=params.get("quiet_reply") is True,
    )


def append_input(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.submit_input_control(
        ExecutionInputControl.from_payload(params)
    )


def update_turn_settings(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.submit_turn_settings_control(
        ExecutionTurnSettingsControl.from_payload(params)
    )


def input_control(server: Any, params: dict[str, Any]) -> Any:
    control_id = required(params, "control_id")
    agent_id = required(params, "agent_id")
    receipt = server.scheduler.input_control(control_id)
    if receipt is None:
        return None
    execution = server.agent_data.execution(str(receipt["execution_id"]))
    if not execution or execution.get("agent_id") != agent_id:
        raise KeyError(control_id)
    return receipt


def withdraw_unstarted(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.withdraw_unstarted(**{
        key: required(params, key) for key in (
            "execution_id", "actor", "binding_id", "operation_id",
            "replacement_execution_id", "performed_by",
        )
    })


def cancel_execution(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = required(params, "actor")
    return server.publish_change(server.scheduler.cancel(
        execution_id,
        actor=actor,
        reason=str(params.get("reason") or ""),
        performed_by=_performed_by(params, actor),
        **({"queued_only": True} if params.get("queued_only") is True else {}),
    ))


def set_priority(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = required(params, "actor")
    priority = int(params.get("priority") or 0)
    return server.publish_change(server.scheduler.set_priority(
        execution_id,
        actor=actor,
        priority=priority,
        performed_by=_performed_by(params, actor),
    ))


def reassign_queued_route(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    actor = required(params, "actor")
    backend_route_id = required(params, "backend_route_id")
    outcome = server.scheduler.reassign_queued_route(
        execution_id,
        actor=actor,
        backend_route_id=backend_route_id,
        performed_by=_performed_by(params, actor),
    )
    return outcome if outcome.get("reassigned") is False else server.publish_change(outcome)


def acknowledge_execution(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.acknowledge(
        required(params, "execution_id"),
        actor=required(params, "actor"),
    )


def register_worker(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.register_worker(
        worker_id=required(params, "worker_id"),
        build_id=required(params, "build_id"),
        capabilities=_capabilities(params),
        pid=int(params.get("pid") or 0),
        state=required(params, "state"),
    )


def activate_worker(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.activate_worker(
        required(params, "worker_id"),
        previous_worker_id=str(params.get("previous_worker_id") or ""),
    )


def set_worker_state(server: Any, params: dict[str, Any]) -> Any:
    server.scheduler.set_worker_state(
        required(params, "worker_id"),
        required(params, "state"),
    )
    return {"ok": True}


def handover_worker(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.handover_worker(required(params, "worker_id"))


def unregister_worker(server: Any, params: dict[str, Any]) -> Any:
    return {
        "ok": True,
        "removed": server.scheduler.unregister_worker(
            required(params, "worker_id")
        ),
    }


def wait_for_claim(server: Any, params: dict[str, Any]) -> Any:
    claimed = server.scheduler.claim_wait(
        worker_id=required(params, "worker_id"),
        capabilities=_capabilities(params),
        lease_seconds=int(params.get("lease_seconds") or 270),
        timeout_seconds=_bounded_timeout(params, default=15.0, maximum=30.0),
    )
    if isinstance(claimed.get("execution"), dict):
        server.publish_change(claimed["execution"])
    return claimed


def start_execution(server: Any, params: dict[str, Any]) -> Any:
    execution_id = required(params, "execution_id")
    worker_id = required(params, "worker_id")
    return server.publish_change(server.scheduler.start(
        execution_id,
        worker_id=worker_id,
        claim_token=required(params, "claim_token"),
    ))


def heartbeat(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.heartbeat(
        required(params, "execution_id"),
        **_claim(params),
        lease_seconds=int(params.get("lease_seconds") or 270),
    )


def prepare_handover(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.prepare_handover(
        required(params, "execution_id"),
        **_claim(params),
    )


def requeue_claim(server: Any, params: dict[str, Any]) -> Any:
    return server.publish_change(server.scheduler.requeue_claim(
        required(params, "execution_id"),
        **_claim(params),
        reason=str(params.get("reason") or ""),
        retry_after_seconds=float(params.get("retry_after_seconds") or 0),
    ))


def wait_for_worker_control(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.wait_for_worker_control(
        required(params, "execution_id"),
        **_claim(params),
        timeout_seconds=_bounded_timeout(params, default=30.0, maximum=60.0),
    )


def complete_input_control(server: Any, params: dict[str, Any]) -> Any:
    receipt = server.scheduler.complete_input_control(
        required(params, "control_id"),
        execution_id=required(params, "execution_id"),
        **_claim(params),
        delivered=bool(params.get("delivered")),
        error=str(params.get("error") or ""),
    )
    if receipt.get("status") == "delivered":
        if turn_control_kind(receipt) == "settings":
            # Both controls share receipt storage and this Worker endpoint;
            # a settings acknowledgement carries no input to put in the trace.
            ExecutionTurnSettingsControl.from_payload(receipt)
        else:
            from .appended_input_projection import materialize_delivered_input

            materialize_delivered_input(server.agent_data, receipt)
    return receipt


def record_provider_event(server: Any, params: dict[str, Any]) -> Any:
    number = params.get("provider_event_number")
    if type(number) is not int or number < 1 or params.get("event_type") != "provider_event":
        raise ValueError("a numbered provider event is required")
    return record_event(server, params, provider_event_number=number)


def record_event(server: Any, params: dict[str, Any], *, provider_event_number: int = 0) -> Any:
    details = params.get("details")
    execution_id = required(params, "execution_id")
    worker_id = required(params, "worker_id")
    event_type = required(params, "event_type")
    event_details = dict(details) if isinstance(details, dict) else {}
    if event_type == "token_usage_delta":
        return server.scheduler.record_token_usage_delta(
            execution_id,
            worker_id=worker_id,
            claim_token=required(params, "claim_token"),
            event_id=required(event_details, "event_id"),
            usage=event_details.get("usage"),
            # Adapters that read usage from a Provider session file after
            # the turn report when each request was made.
            occurred_at=str(event_details.get("occurred_at") or ""),
        )
    if event_type == "provider_event":
        event_details = redact_sensitive_mapping(event_details)
    activity = server.scheduler.append_event(
        execution_id,
        worker_id=worker_id,
        claim_token=required(params, "claim_token"),
        event_type=event_type,
        details=event_details,
        provider_event_number=provider_event_number,
    )
    if activity:
        server.project_activity(execution_id, event_type, activity)
    return {"ok": True}


def checkpoint(server: Any, params: dict[str, Any]) -> Any:
    saved = params.get("checkpoint")
    if not isinstance(saved, dict):
        raise ValueError("execution checkpoint must be an object")
    return server.publish_change(server.scheduler.checkpoint(
        required(params, "execution_id"),
        **_claim(params),
        checkpoint=saved,
    ))


def reassign_capacity(server: Any, params: dict[str, Any]) -> Any:
    return server.publish_change(server.scheduler.reassign_capacity(
        required(params, "execution_id"),
        **_claim(params),
        backend_route_id=required(params, "backend_route_id"),
    ))


def quota_states(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.binding_quota_states(params.get("bindings"))


def configure_quota_overrides(server: Any, params: dict[str, Any]) -> Any:
    return server.publish_change(
        server.scheduler.configure_binding_quota_overrides(params.get("policies"))
    )


def forget_quota_overrides(server: Any, params: dict[str, Any]) -> Any:
    return server.scheduler.forget_binding_quota_overrides(params.get("binding_ids"))


def configure_capacity(server: Any, params: dict[str, Any]) -> Any:
    account = server.accounts.get(required(params, "account_id"))
    for key in (
        "dispatch_interval_min_seconds",
        "dispatch_interval_max_seconds",
    ):
        if key not in params:
            raise ValueError(f"{key} is required")
    limit = params.get("max_concurrency")
    if "max_concurrency" in params and (
        type(limit) is not int or not MIN_ACCOUNT_CONCURRENCY <= limit <= MAX_ACCOUNT_CONCURRENCY
    ):
        raise ValueError(f"max_concurrency must be an integer from {MIN_ACCOUNT_CONCURRENCY} to {MAX_ACCOUNT_CONCURRENCY}")
    setting = server.scheduler.configure_capacity(
        account.capacity_key,
        limit,
        float(params.get("dispatch_interval_min_seconds") or 0),
        float(params.get("dispatch_interval_max_seconds") or 0),
        actor=required(params, "actor"),
        close_threshold=params.get("close_threshold"),
        allow_credits=params.get("allow_credits"),
    )
    return {
        "ok": True,
        "account_id": account.account_id,
        "close_threshold": setting.get("close_threshold"),
        "allow_credits": setting["allow_credits"],
        "credits_supported": setting["credits_supported"],
        "max_concurrency": int(setting["limit"]),
        "dispatch_interval_min_seconds": float(
            setting["dispatch_interval_min_seconds"]
        ),
        "dispatch_interval_max_seconds": float(
            setting["dispatch_interval_max_seconds"]
        ),
        "updated_by": str(setting["updated_by"]),
        "updated_at": str(setting["updated_at"]),
    }


def finish_execution(server: Any, params: dict[str, Any]) -> Any:
    result = params.get("result")
    if not isinstance(result, dict):
        raise ValueError("execution result must be an object")
    execution_result = ExecutionResult.from_payload(result)
    finished = server.scheduler.finish(
        execution_result,
        **_claim(params),
    )
    server.record_accounted_usage(finished)
    server.record_provider_default_effort(finished)
    snapshot = server.publish_change(finished)
    if execution_result.usage:
        server.notification_publisher.publish(
            business_projection_subject("token-usage", "snapshot"),
            {"kind": "changed", "fields": ["usage"]},
        )
    return snapshot


RPC_HANDLERS: dict[str, RpcHandler] = {
    "health": health,
    "agent_data.fork": agent_data_fork,
    "agent_data.fork_inheritance": agent_data_fork_inheritance,
    "agent_data.initialization_context": agent_data_initialization_context,
    "agent_data.frozen_fork_references": agent_data_frozen_fork_references,
    "agent_data.promote_initialization": agent_data_promote_initialization,
    "agent_data.initialization_execution": agent_data_initialization_execution,
    "agent_data.initialization_session_fact": agent_data_initialization_session_fact,
    "agent_data.reset_context": agent_data_reset_context,
    "agent_data.schema_marker": agent_data_schema_marker,
    **{"agent_data." + method: partial(_agent_command, method) for method in COMMANDS},
    "execution.continuation_readiness": continuation_readiness,
    "agent_data.validate_codex_start_history": validate_codex_start_history,
    "agent_data.prepare_context_preservation": prepare_context_preservation,
    "agent_data.commit_context_preservation": commit_context_preservation,
    "agent_data.chat_read": agent_data_chat_read,
    "agent_data.context_read": agent_data_context_read,
    "accounts.usage": account_usage,
    "accounts.list": list_accounts,
    "accounts.resolve": resolve_account,
    "runtime.catalog": runtime_catalog,
    "execution.submit": submit_execution,
    "execution.states": execution_states,
    "execution.status": execution_status,
    "execution.generation_source": execution_generation_source,
    "execution.tool_observations": execution_tool_observations,
    "execution.input_diagnostics": execution_input_diagnostics,
    "execution.record": execution_record,
    "execution.token_usage": execution_token_usage,
    "execution.wait": wait_for_execution,
    "execution.input.append": append_input,
    "execution.turn_settings.update": update_turn_settings,
    "execution.input.get": input_control,
    "execution.unstarted.withdraw": withdraw_unstarted,
    "execution.cancel": cancel_execution,
    "execution.priority": set_priority,
    "execution.route.reassign": reassign_queued_route,
    "execution.acknowledge": acknowledge_execution,
    "scheduler.worker.register": register_worker,
    "scheduler.worker.activate": activate_worker,
    "scheduler.worker.state": set_worker_state,
    "scheduler.worker.handover": handover_worker,
    "scheduler.worker.unregister": unregister_worker,
    "scheduler.claim.wait": wait_for_claim,
    "scheduler.start": start_execution,
    "scheduler.heartbeat": heartbeat,
    "scheduler.handover.prepare": prepare_handover,
    "scheduler.requeue": requeue_claim,
    "scheduler.control.wait": wait_for_worker_control,
    "scheduler.input.complete": complete_input_control,
    "scheduler.event": record_event,
    "scheduler.provider_event": record_provider_event,
    "scheduler.checkpoint": checkpoint,
    "scheduler.capacity.reassign": reassign_capacity,
    "scheduler.quota_states": quota_states,
    "scheduler.quota_overrides.configure": configure_quota_overrides,
    "scheduler.quota_overrides.forget": forget_quota_overrides,
    "scheduler.capacity.configure": configure_capacity,
    "scheduler.finish": finish_execution,
}
