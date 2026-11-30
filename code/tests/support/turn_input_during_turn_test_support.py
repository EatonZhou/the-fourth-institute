"""Shared test fixtures for turn input during turn."""

from __future__ import annotations
from types import SimpleNamespace
from unittest import mock


def _native_invocation():
    return SimpleNamespace(
        request=SimpleNamespace(
            runtime_options={"provider_profile": "deepseek_primary", "tools": [], "session_key": "resident:resident_x"},
            operation="turn", input_media=(), execution_id="execution-1", cwd="/work", permission_profile="",
            session=SimpleNamespace(binding_id="resident:resident_x"),
        ),
        session=SimpleNamespace(backend_route_id="deepseek_primary", backend_session_id="dsh-session-1"),
        user_prompt="audit the module", system_context="", attach_system_context=False,
        is_new_backend_session=False, recovery_checkpoint={}, provider_error_recovery=None,
        provider_event_processor=None, harness_tools=(), tool_batch_processor=None,
    )


def _native_context(*controls: dict) -> mock.Mock:
    queued = list(controls)
    context = mock.Mock()
    context.is_cancelled.return_value = False
    context.execution_started_at = ""
    context.has_turn_control_provider.return_value = True
    context.next_turn_control.side_effect = lambda: queued.pop(0) if queued else None
    return context
