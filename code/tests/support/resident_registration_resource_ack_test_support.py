"""Shared test fixtures for resident registration resource ack."""

from __future__ import annotations
from tests.support.runtime_configuration_support import configure_runtime
from pathlib import Path
import socket
import subprocess
import pytest
from management_portal.society_service import invariant_locks; from management_portal.society_service.resident import domain as resident_domain, registration_domain as resident_registration_domain
from management_portal.society_service import project_folders
from tests.support.society_service_test_support import install_resource_boundary
from tests.support.isa_test_support import isolated_instruction_store
from tests.support.resident_creation_test_support import _new_session_payload
from management_portal.execution.providers.codex import runtime_settings as codex_runtime_settings


@pytest.fixture
def registration(isolated_instruction_store, monkeypatch, tmp_path):
    from tests.support.directory_fixture_support import install_directory_owners
    install_directory_owners()
    isolated_instruction_store.mkdir(parents=True, exist_ok=True)
    configure_runtime(component='society' if str('0') == '1' else '')
    monkeypatch.setattr(invariant_locks, "_ROOT_PROVIDER", lambda: tmp_path / "locks")
    monkeypatch.setattr(project_folders, "project_root_for_id", lambda _: isolated_instruction_store)
    monkeypatch.setattr(resident_registration_domain, "safe_absolute_path", lambda raw: Path(raw).resolve(strict=False))
    monkeypatch.setattr(
        codex_runtime_settings,
        "codex_runtime_catalog",
        lambda **_kwargs: {
            "models": ["test-model"],
            "default_model": "test-model",
            "efforts_by_model": {"test-model": ["high"]},
            "default_efforts_by_model": {"test-model": "high"},
            "service_tiers_by_model": {"test-model": []},
        },
    )

    def reject(*args, **kwargs):
        raise AssertionError("Registration ACK tests prohibit external effects")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(subprocess, "Popen", reject)
    # Lineage reads also project quota state; this fixture owns that service
    # boundary while preserving the ban on sockets and subprocesses.
    from management_portal.execution.service import ExecutionService
    monkeypatch.setattr(ExecutionService, "binding_quota_states",
                        lambda _self, bindings: {key: {"state": "open", "reason": ""} for key in bindings})
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service import execution_client
    history = get_agent_data_store()
    monkeypatch.setattr(execution_client, "agent_context_snapshot", history.agent_context_snapshot)
    from types import SimpleNamespace
    from management_portal.execution.service_rpc import agent_data_chat_read
    owner = SimpleNamespace(agent_data=history)
    def read_chat(method, *args, **kwargs):
        return agent_data_chat_read(owner, {"method": method, "args": list(args), "kwargs": kwargs})
    from management_portal.society_service.resident import conversation_stream
    monkeypatch.setattr(conversation_stream, "read_agent_chat", read_chat)
    monkeypatch.setattr(conversation_stream.get_repository().history, "read_chat", read_chat)
    monkeypatch.setattr(execution_client, "fork_inheritance", history.fork_inheritance)
    def fork(source_agent_id, target_agent_id, *, actor, segment_ids):
        return history.fork_agent(source_agent_id=source_agent_id, target_agent_id=target_agent_id,
                                  segment_ids=segment_ids, actor_ref=actor)
    monkeypatch.setattr(execution_client, "fork_agent_data", fork)
    resources = install_resource_boundary(monkeypatch, synthetic_residents=False)
    parent = resident_domain.register_resident(_new_session_payload("ACK parent"), "sample_admin")
    return parent, resources


def mark_deleted(store, resident_id):
    store.remove_residents([{
        "resident_id": resident_id,
        "deleted_at": "2026-10-08T00:00:00Z",
        "deleted_by": "sample_admin",
    }])
