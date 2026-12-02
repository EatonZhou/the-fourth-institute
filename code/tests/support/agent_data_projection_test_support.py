"""Shared fixtures and builders for agent data projection."""

from __future__ import annotations

from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.message_projection import project_message
from management_portal.execution.session.manager import RuntimeSession


def _turn_request(agent_id: str) -> ExecutionRequest:
    return ExecutionRequest.new(
        actor="sample_admin",
        prompt="inspect the code",
        service_type="agent_session",
        provider="codex",
        operation="turn",
        agent_id=agent_id,
        correlation_id="job_projection",
        session=SessionOptions(
            mode="persistent",
            binding_id=f"resident:{agent_id}",
            backend_route_id="zero",
        ),
    )


def _runtime_session(
    request: ExecutionRequest,
    backend_session_id: str,
    *,
    is_new: bool = False,
) -> RuntimeSession:
    return RuntimeSession(
        mode="persistent",
        binding_id=request.session.binding_id,
        backend_session_id=backend_session_id,
        backend_route_id="zero",
        is_new_backend_session=is_new,
    )


def _invocation(
    request: ExecutionRequest,
    session: RuntimeSession,
) -> BackendInvocation:
    return BackendInvocation(
        request=request,
        session=session,
        user_prompt=request.prompt,
        system_context="",
        attach_system_context=False,
        is_new_backend_session=session.is_new_backend_session,
    )


def _deliver_captured_message(store: AgentDataStore, agent_id: str, segment_id: str) -> None:
    segment = store.segment(segment_id)
    message = project_message(segment_id, segment["metadata"]["message"], segment["content"])
    store.project_chat_message(agent_id, message)


def capture_reply(projector, request, item_id, text):
    """Capture a completed output before the conversation consumes its segment."""
    from management_portal.execution.agent_data.data_store import stable_segment_id

    projector.observe_runtime_event(request.execution_id, "provider_output", {
        "id": item_id, "text": text, "final": True,
    })
    return stable_segment_id("provider-model", request.execution_id, item_id)
