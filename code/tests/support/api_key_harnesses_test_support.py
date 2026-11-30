"""Shared test fixtures for api key harnesses."""

from __future__ import annotations
from types import SimpleNamespace
import pytest
from management_portal.execution import isa


KEY = "sk-gateway-test"


def _call(handler, caller="alice", **arguments):
    invocation = SimpleNamespace(caller=caller, argument=lambda name, default=None: arguments.get(name, default),
                                 expected_version_for=lambda object_id: None)
    return handler(invocation)


def _account(account_id: str, provider: str, api_id: str = "gateway"):
    """Use the compatible route created by CreateModelApi, without registering it twice."""
    from management_portal.execution.accounts.registrations import registration
    row = registration(account_id)
    assert row is not None and row["provider"] == provider
    assert row["kind"] == "api_profile" and row["config"]["api_id"] == api_id
    return row


@pytest.fixture
def gateway(tmp_path):
    """A gateway that speaks Chat Completions, Responses and Anthropic Messages (x-api-key)."""
    key = tmp_path / "gateway.key"
    key.write_text(KEY + "\n")
    key.chmod(0o600)
    entry = {"api_id": "gateway", "base_url": "https://gateway.invalid/v1", "default_model": "gpt-test",
             "secret_file": str(key), "provider": "example", "headers": {"X-Team": "lab"},
             "models": [{"id": "gpt-test", "reasoning_efforts": ["low", "high", "max", "ultra"], "context_window": 200000},
                        {"id": "gpt-mini"}],
             "protocols": {"openai_responses": {}, "anthropic_messages": {"auth": "x-api-key"}}}
    _call(isa.create_model_api, **entry)
    return SimpleNamespace(entry=entry, key_file=key)
