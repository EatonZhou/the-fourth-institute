"""Shared test fixtures for antigravity."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import mock
import pytest
from management_portal.execution.providers import antigravity_accounts as accounts
from management_portal.execution.providers.antigravity_client import AcpClient
from management_portal.execution.backend_contracts import BackendContext


FAKE = Path(__file__).with_name("fake_antigravity.py")


@pytest.fixture
def agent(monkeypatch, tmp_path):
    from management_portal.execution.providers.antigravity import cli_backend as backend
    def fake_connection(account_id, *, portal_only=False, **callbacks):
        args = [sys.executable, str(FAKE)]
        if portal_only:
            args += ["--include-default-customizations=false", "--agent", "portal-tools-only"]
        return AcpClient(args, env=accounts.environment(account_id), **callbacks)
    monkeypatch.setattr(backend, "connect_account", fake_connection)
    monkeypatch.setattr(accounts, "command", lambda env: [sys.executable, str(FAKE)])
    monkeypatch.setattr(accounts, "account_for_route", lambda route: {"account_id": "antigravity_one", "route_id": "one"})
    monkeypatch.setattr(accounts, "account_home", lambda provider, account: tmp_path)
    monkeypatch.setattr(accounts, "account_runtime", lambda *args: tmp_path)
    monkeypatch.setattr(accounts, "environment", lambda account: {"GEMINI_HOME": str(tmp_path)})
    return tmp_path


def invocation(root, text="hello", *, sid="", tools=(), media=(), owner=True, execution="execution-test"):
    return SimpleNamespace(
        request=SimpleNamespace(runtime_options={"provider_profile": "one", "model": "gemini-test"},
            operation="turn", execution_id=execution, cwd=str(root), provider="antigravity",
            permission_profile="owner" if owner else "restricted", input_media=tuple(media)),
        session=SimpleNamespace(backend_route_id="one", backend_session_id=sid),
        user_prompt=text, system_context="Portal rules", session_system_context="All Portal rules",
        attach_system_context=True, recovery_checkpoint={}, harness_tools=tuple(tools),
        available_harness_tool_names=frozenset(), tool_batch_processor=None, provider_event_processor=mock.Mock())


def context(cancel=None):
    events, state = [], {"execution_events": []}
    result = BackendContext(emit_event=lambda *args: state["execution_events"].append(args), cancellation_requested=cancel or (lambda: False),
        set_interrupt_target=lambda *args: None, set_provider_recovery_state=lambda value: state.update(value),
        provider_event_observer=lambda p, s, r, e: events.append(e),
        update_context_usage=lambda usage, window: state.update(context=usage, window=window))
    return result, events, state


def requests(root):
    return [json.loads(line) for line in (root / "requests.jsonl").read_text().splitlines()]
