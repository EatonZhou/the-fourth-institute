"""Shared test fixtures for subagent trace."""

from __future__ import annotations
from management_portal.execution.agent_data.data_projection import AgentDataProjector
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.session.manager import RuntimeSession


AGENT = "resident_subagent_trace"


SINCE = "2026-10-07T00:00:00.000Z"


def _turn(agent: str = AGENT) -> tuple[AgentDataStore, AgentDataProjector, ExecutionRequest, str]:
    store = AgentDataStore()
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="look into it", service_type="agent_session", provider="claude",
        operation="turn", agent_id=agent,
        session=SessionOptions(mode="persistent", binding_id=f"resident:{agent}", backend_route_id="one"),
    )
    session = RuntimeSession(
        mode="persistent", binding_id=request.session.binding_id, backend_session_id="session-1",
        backend_route_id="one", is_new_backend_session=False,
    )
    projector = AgentDataProjector(store)
    projector.begin(request, session, created_at=SINCE)
    projector.observe_invocation(request.execution_id, BackendInvocation(
        request=request, session=session, user_prompt=request.prompt, system_context="",
        attach_system_context=False, is_new_backend_session=False,
    ), [])
    return store, projector, request, store.latest_provider_session_ref(agent)
