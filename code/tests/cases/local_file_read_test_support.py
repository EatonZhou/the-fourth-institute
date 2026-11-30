"""Shared test fixtures for local file read."""

from dataclasses import replace
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.session_manager import RuntimeSession


def invocation(provider="codex", options=None, **request_fields):
    request = ExecutionRequest(
        execution_id="execution-file-capability-test", actor="test-only",
        prompt="test", service_type="agent_session", provider=provider,
        operation="turn", runtime_options=options or {},
    )
    request = replace(request, **request_fields)
    session = RuntimeSession(
        mode="stateless", binding_id="", backend_session_id="",
        is_new_backend_session=True,
    )
    return BackendInvocation(request, session, "test", "", False, True)
