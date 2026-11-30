"""ExecutionService answers every wire method its clients send, through one table.

The business facade, the Worker's SchedulerClient, the WorkerManager and the
transport's health probe name their wire methods as string literals; the
server looks each one up in ``RPC_HANDLERS``.  A method missing from the table
fails only when a client sends it, with "unsupported ExecutionService method".

:module: execution.service
:importance: P2
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from management_portal.execution import service
from management_portal.execution.service import ExecutionServiceServer
from management_portal.execution.service_rpc import RPC_HANDLERS
from management_portal.runtime import runtime_status
from management_portal.society_service import execution_client
from tests.support.execution_layer_test_support import _close, _stack







def test_an_unknown_method_is_refused_before_any_handler_runs():
    """未登记的方法名直接被拒绝，不触达调度器"""
    server = object.__new__(ExecutionServiceServer)
    with pytest.raises(ValueError, match="unsupported ExecutionService method: execution.unknown"):
        server.dispatch("execution.unknown", {})


def test_society_fork_and_reset_use_execution_owner_socket(isolated_portal_case, tmp_path, monkeypatch):
    """Use the signed transport and the Execution owner’s durable replay rules."""
    _, server, thread, client, service = _stack(tmp_path)
    monkeypatch.setattr(execution_client, "service", lambda: service)
    actor = "sample_admin"
    source, target = "e2_fork_source", "e2_fork_target"
    store = server.agent_data
    try:
        store.ensure_agent(source, actor_ref=actor)
        segment = store.put_segment(segment_type="model", content="inherited work")
        store.append_agent_segments(source, [segment], actor_ref=actor)
        receipt = execution_client.fork_agent_data(source, target, actor=actor, segment_ids=[segment])
        assert receipt["segment_count"] == 1
        assert execution_client.fork_agent_data(source, target, actor=actor, segment_ids=[segment]) == receipt
        assert execution_client.fork_inheritance(target)["source_agent_id"] == source
        assert execution_client.initialization_context(target, "absent-binding")["segment_ids"] == [segment]
        assert execution_client.initialization_execution("absent-execution") == {}

        with pytest.raises(ValueError, match="repeated Segment identities"):
            execution_client.fork_agent_data(source, "invalid_target", actor=actor, segment_ids=[segment, segment])
        with pytest.raises(ValueError, match="actor is required"):
            client.request("agent_data.reset_context", {"agent_id": target, "reset_at": "2026-11-30T00:00:00Z"})

        reset = {"actor_ref": actor, "reset_at": "2026-11-30T00:00:00Z"}
        operation = execution_client.reset_provider_context(target, **reset)
        assert operation
        assert execution_client.reset_provider_context(target, **reset) == operation
        with store.database.read() as connection:
            row = connection.execute("SELECT data_json FROM agent_operations WHERE operation_id=%s",
                                     (operation,)).fetchone()
        assert row["data_json"]["actor_ref"] == actor
    finally:
        _close(server, thread)


def test_gateway_reads_only_execution_schema_marker_over_the_owner_socket(isolated_portal_case, tmp_path, monkeypatch):
    _, server, thread, client, _ = _stack(tmp_path)
    monkeypatch.setattr(runtime_status, "configuration",
                        lambda: SimpleNamespace(service_socket=lambda owner: client.socket_path))
    try:
        marker = server.agent_data.health()["schema"]
        assert marker
        status = runtime_status.portal_runtime_status()
        assert status["ready"]
        assert status["agent_data"]["actual_schema"] == marker
    finally:
        _close(server, thread)
    unavailable = runtime_status.portal_runtime_status()
    assert not unavailable["ready"] and unavailable["retryable"]
