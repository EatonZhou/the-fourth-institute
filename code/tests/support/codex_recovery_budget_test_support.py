"""Shared test fixtures for codex recovery budget."""

from __future__ import annotations
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.harness.core import ProviderErrorRecoveryPolicy
from management_portal.execution.session.manager import RuntimeSession


def _invocation() -> BackendInvocation:
    request = ExecutionRequest.new(
        actor="CASE-A", prompt="isolated recovery test", service_type="agent_session",
        provider="codex", operation="turn", cwd="/tmp",
        session=SessionOptions(mode="persistent", binding_id="test:recovery-budget", backend_route_id="one"),
    )
    return BackendInvocation(
        request=request,
        session=RuntimeSession(
            mode="persistent", binding_id=request.session.binding_id,
            backend_session_id="019f0000-0000-7000-8000-000000000991",
            backend_route_id="one", is_new_backend_session=False,
        ),
        user_prompt=request.prompt, system_context="", attach_system_context=False,
        is_new_backend_session=False,
        provider_error_recovery=ProviderErrorRecoveryPolicy(),
    )
