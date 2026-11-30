"""Shared test fixtures for codex message replay."""

from __future__ import annotations
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.session_manager import RuntimeSession


def _request_session():
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="continue", service_type="agent_session", provider="codex",
        operation="turn", cwd="/tmp", agent_id="resident_111111111111",
        session=SessionOptions(mode="persistent", binding_id="resident:replay", backend_route_id="zero"),
    )
    session = RuntimeSession(mode="persistent", binding_id=request.session.binding_id,
                             backend_session_id="thread-one", backend_route_id="zero",
                             is_new_backend_session=False)
    return request, session
