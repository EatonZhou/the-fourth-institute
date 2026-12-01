from __future__ import annotations

from typing import Any

from management_portal.execution.session.manager import SessionManager




def service():
    # Resolve lazily so tests and service-process bootstraps can replace the
    # ExecutionService transport without importing it into domain modules.
    from management_portal.execution.service import ExecutionService

    return ExecutionService()


def is_unavailable(error: BaseException) -> bool:
    from management_portal.execution.transport import ExecutionServiceUnavailable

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
    return service().client.request("agent_data.chat_read", {
        "method": method, "args": list(args), "kwargs": kwargs,
    })


def _read_agent_context(method: str, *args: Any, **kwargs: Any) -> Any:
    return service().client.request("agent_data.context_read", {
        "method": method, "args": list(args), "kwargs": kwargs,
    })


def agent_context_snapshot(agent_id: str, **kwargs: Any) -> dict[str, Any]:
    return _read_agent_context("agent_context_snapshot", agent_id, **kwargs)


def delivery_context_snapshot(agent_id: str, *, message_id: str, binding_id: str = "") -> dict[str, Any]:
    return _read_agent_context("delivery_context_snapshot", agent_id, message_id=message_id, binding_id=binding_id)


def validate_codex_start_history(agent_id, *, binding_id, thread_id, route_id, settings, prompt):
    """Check a Resident's first input before queueing, using its current binding and admission window."""
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.harness.history import approximate_value_tokens
    from management_portal.execution.providers.codex.backend import CodexBackend
    from management_portal.execution.providers.codex.history import response_items_from_segments
    from management_portal.execution.providers.codex.history_delivery import CodexHistoryDelivery
    from management_portal.execution.providers.codex.runtime_settings import codex_cli_overrides

    store = get_agent_data_store()
    if store.binding_has_accepted_input(binding_id, agent_id=agent_id):
        return
    if not store.agent(agent_id):
        return  # A new identity has no inherited history.
    snapshot = store.delivery_context_snapshot(agent_id, message_id="", binding_id=binding_id)
    segments = snapshot["segments"]
    if segments:
        options = {} if settings.get("inherit_session_runtime") else codex_cli_overrides(settings)
        window = CodexBackend().context_window_for_session(options, route_id, thread_id)
        if thread_id:
            refs = [{"segment_id": item["segment_id"], "provider_turn_id": item.get("provider_turn_id", "")}
                    for item in segments]
            CodexHistoryDelivery(
                references=refs, route_id=route_id, agent_id=agent_id, actor="", execution_id="",
                store=store, send=None, context_window_tokens=window.tokens, automatic=True,
                input_tokens=approximate_value_tokens(prompt),
            ).initialize(thread_id, validate_only=True)
        else:
            from management_portal.execution.providers.codex.history_delivery import fit_import
            fit_import(response_items_from_segments(segments), window.tokens, automatic=True,
                       input_tokens=approximate_value_tokens(prompt))


def prepare_context_preservation(agent_id: str, **kwargs: Any) -> dict[str, Any]:
    """In-process Execution owner port, like the other AgentData operations.

    The Resident domain has authorized and drained the source. Execution owns
    validation of the ordered database window and its retry receipt.
    """
    from management_portal.execution.context.preservation import prepare_context_preservation
    return prepare_context_preservation(agent_id, **kwargs)


def commit_context_preservation(prepared: dict[str, Any]) -> dict[str, Any]:
    from management_portal.execution.context.preservation import commit_context_preservation
    return commit_context_preservation(prepared)


def context_preservation_capabilities() -> dict[str, Any]:
    from management_portal.execution.context.preservation import context_preservation_capabilities
    return context_preservation_capabilities()


def context_evidence_snapshot(agent_id: str) -> dict[str, Any]:
    return _read_agent_context("context_evidence_snapshot", agent_id)


def input_source_segment_id(agent_id: str, message_id: str) -> str:
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    store = get_agent_data_store()
    message = store.chat_message(agent_id, message_id)
    if not message:
        from .resident.conversation_stream import get_repository
        accepted = get_repository().message(agent_id, message_id)
        if accepted:
            message = store.display_chat_message(agent_id, accepted)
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
