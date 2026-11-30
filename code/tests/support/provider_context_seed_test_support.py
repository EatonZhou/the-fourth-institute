"""Shared test fixtures for provider context seed."""

from __future__ import annotations
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.context.seed import CONTEXT_SEED_SCHEMA
from management_portal.execution.requests import build_agent_turn_request
from management_portal.execution.session.manager import RuntimeSession


def _invocation(provider: str) -> BackendInvocation:
    request = build_agent_turn_request(
        actor="sample_admin",
        prompt="new question",
        provider=provider,
        correlation_id="provider-context-seed",
        cwd="/tmp/provider-context-seed",
        binding_id="resident:context-seed",
        metadata={
            "fork_context_input": {
                "schema": CONTEXT_SEED_SCHEMA,
                "segments": [{"segment_id": "segment-parent-window"}],
                "prompt": "new question",
            },
        },
    )
    return BackendInvocation(
        request=request,
        session=RuntimeSession(
            mode="persistent",
            binding_id="resident:context-seed",
            backend_session_id="",
            is_new_backend_session=True,
        ),
        user_prompt=request.prompt,
        system_context="",
        attach_system_context=False,
        is_new_backend_session=True,
    )
