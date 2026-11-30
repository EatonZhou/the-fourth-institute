"""Shared test fixtures for dsh backend."""

from types import SimpleNamespace
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.backend_contracts import BackendInvocation


def invocation(provider, options, route=""):
    request = ExecutionRequest.new(service_type="agent_session", provider=provider, operation="turn", actor="test",
        agent_id="resident:test", cwd="/workspace", prompt="hello", permission_profile="owner",
        session=SessionOptions(mode="persistent", binding_id="resident:test", backend_route_id=route), runtime_options=options)
    session = SimpleNamespace(backend_route_id=route, backend_session_id="", is_new_backend_session=True)
    return BackendInvocation(request, session, "hello", "instructions", True, True)
