from __future__ import annotations

from functools import partial
from typing import Any

from management_common.operation.errors import OperationError
from management_portal.execution.agent_data_contract import CHAT_READS, COMMANDS, MESSAGE_PAIR_READS, CodexHistoryBudgetExceeded
from management_portal.execution.service_client import get_execution_service as service
from management_portal.execution.session.manager import SessionManager
from management_portal.execution.transport import ExecutionServiceUnavailable


from management_portal.execution.transaction_facts import install_input_binding_port as install_input_binding_port
from management_portal.execution.continuation_policy import successor_request as successor_request


def continuation_readiness(provider, route, facts, ended_at, *, process_only=False):
    return service().client.request("execution.continuation_readiness", {
        "provider": provider, "route": route, "facts": facts, "ended_at": ended_at, "process_only": process_only,
    })


def is_unavailable(error: BaseException) -> bool:
    return isinstance(error, ExecutionServiceUnavailable)


def sessions() -> SessionManager:
    return SessionManager()


def health() -> dict[str, Any]:
    return service().health()


def configure_binding_quota_overrides(policies: list[dict[str, Any]]) -> dict[str, Any]:
    return service().configure_binding_quota_overrides(policies)


def forget_binding_quota_overrides(binding_ids: list[str]) -> dict[str, Any]:
    return service().forget_binding_quota_overrides(binding_ids)


def token_usage(
    *,
    start_hour: str,
    end_hour: str,
    provider: str = "codex",
    include_accounts: bool = False,
) -> dict[str, Any]:
    return service().token_usage(
        start_hour=start_hour,
        end_hour=end_hour,
        provider=provider,
        include_accounts=include_accounts,
    )


def fork_agent_data(source_agent_id: str, target_agent_id: str, *, actor: str,
                    segment_ids: list[str]) -> dict[str, Any]:
    return service().client.request("agent_data.fork", {
        "source_agent_id": source_agent_id, "target_agent_id": target_agent_id,
        "segment_ids": segment_ids, "actor": actor,
    })


def fork_inheritance(agent_id: str, *, include_compaction: bool = False) -> dict[str, Any]:
    return service().client.request("agent_data.fork_inheritance", {
        "agent_id": agent_id, "include_compaction": include_compaction,
    })


def read_agent_chat(method: str, *args: Any, **kwargs: Any) -> Any:
    """Read Chat through the signed Execution service. The owner validates the method."""
    result = service().client.request("agent_data.chat_read", {
        "method": method, "args": list(args), "kwargs": kwargs,
    })
    if method in MESSAGE_PAIR_READS:
        return {(agent, message): value for agent, message, value in result}
    return result


def _agent_command(method: str, *args, **kwargs):
    return service().client.request("agent_data." + method, {"args": list(args), "kwargs": kwargs})


class AgentDataClient:
    """Conversation and lifecycle operations published by ExecutionService."""

    def __getattr__(self, method: str):
        if method in CHAT_READS:
            return partial(read_agent_chat, method)
        if method in COMMANDS:
            return partial(_agent_command, method)
        raise AttributeError(method)


agent_data = AgentDataClient()


def _read_agent_context(method: str, *args: Any, **kwargs: Any) -> Any:
    return service().client.request("agent_data.context_read", {
        "method": method, "args": list(args), "kwargs": kwargs,
    })


def agent_context_snapshot(agent_id: str, **kwargs: Any) -> dict[str, Any]:
    return _read_agent_context("agent_context_snapshot", agent_id, **kwargs)


def delivery_context_snapshot(agent_id: str, *, message_id: str, binding_id: str = "") -> dict[str, Any]:
    return _read_agent_context("delivery_context_snapshot", agent_id, message_id=message_id, binding_id=binding_id)


def validate_codex_start_history(agent_id, *, binding_id, thread_id, route_id, settings, prompt):
    try:
        return service().client.request("agent_data.validate_codex_start_history", {
            "agent_id": agent_id, "binding_id": binding_id, "thread_id": thread_id,
            "route_id": route_id, "settings": settings, "prompt": prompt,
        })
    except OperationError as exc:
        if exc.code != "history_import_budget":
            raise
        raise CodexHistoryBudgetExceeded(exc.details["estimated_tokens"], exc.details["available_tokens"]) from exc


def prepare_context_preservation(agent_id: str, **kwargs: Any) -> dict[str, Any]:
    return service().client.request("agent_data.prepare_context_preservation", {"agent_id": agent_id, **kwargs})


def commit_context_preservation(prepared: dict[str, Any]) -> dict[str, Any]:
    return service().client.request("agent_data.commit_context_preservation", {"prepared": prepared})


def context_preservation_capabilities() -> dict[str, Any]:
    from management_portal.execution.context.preservation import context_preservation_capabilities
    return context_preservation_capabilities()


def context_evidence_snapshot(agent_id: str) -> dict[str, Any]:
    return _read_agent_context("context_evidence_snapshot", agent_id)


def input_source_segment_id(agent_id: str, message_id: str) -> str:
    message = agent_data.chat_message(agent_id, message_id)
    if not message:
        from .resident.conversation_stream import get_repository
        accepted = get_repository().message(agent_id, message_id)
        if accepted:
            message = agent_data.display_chat_message(agent_id, accepted)
    return str((message or {}).get("segment_id") or "")


def latest_provider_session_ref(agent_id: str, *, since: str = "") -> str:
    return _read_agent_context("latest_provider_session_ref", agent_id, since=since)


def latest_context_compaction(agent_id: str, *, since: str = "") -> dict[str, Any] | None:
    return _read_agent_context("latest_context_compaction", agent_id, since=since)


def initialization_context(agent_id: str, binding_id: str) -> dict[str, Any]:
    return service().client.request("agent_data.initialization_context", {
        "agent_id": agent_id, "binding_id": binding_id,
    })


def frozen_initialization_segments(agent_id: str) -> list[dict[str, str]]:
    return service().client.request("agent_data.frozen_fork_references", {"agent_id": agent_id})


def promote_initialization_session(*, actor_ref: str, **kwargs: Any) -> dict[str, Any]:
    return service().client.request("agent_data.promote_initialization", {**kwargs, "actor": actor_ref})


def initialization_execution(execution_id: str) -> dict[str, Any]:
    return service().client.request("agent_data.initialization_execution", {"execution_id": execution_id})


def initialization_session_fact(agent_id: str, binding_id: str) -> dict[str, Any]:
    return service().client.request("agent_data.initialization_session_fact", {
        "agent_id": agent_id, "binding_id": binding_id,
    })


def message_in_context(agent_id: str, message_id: str, *, since: str = "") -> bool:
    return _read_agent_context("message_in_context", agent_id, message_id, since=since)



def provider_user_prompts(
    *,
    provider: str,
    backend_session_id: str,
) -> list[dict[str, Any]]:
    return _read_agent_context(
        "provider_user_prompts",
        provider=provider,
        backend_session_id=backend_session_id,
    )


def message_provider_prompts(agent_id: str, message_id: str) -> list[dict[str, Any]]:
    return _read_agent_context("message_provider_prompts", agent_id, message_id)


def reset_provider_context(agent_id: str, *, reset_at: str, actor_ref: str) -> str:
    return service().client.request("agent_data.reset_context", {
        "agent_id": agent_id, "reset_at": reset_at, "actor": actor_ref,
    })
