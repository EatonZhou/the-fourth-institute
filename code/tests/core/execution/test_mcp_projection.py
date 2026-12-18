"""Native MCP projection, credential access and observable startup state.

:module: execution.harness
"""
import json
from types import SimpleNamespace

import pytest

from tests.support.folder_file_addresses_test_support import folders  # noqa: F401

from management_portal.execution.resident import mcp_projection as projection
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.resources.errors import ResourceServiceUnavailable

REF = "tool_000000000001"
ACTOR = "resident_000000000001"


def test_native_mcp_capability_follows_adapter():
    assert {p for p, provider in AGENT_PROVIDERS.items()
            if "native_mcp" in provider.harness_capabilities()} == {"claude", "codex", "dsh", "opencode"}


def test_rotation_outage_and_revocation(monkeypatch):
    monkeypatch.setattr(projection.permission_system, "allows", lambda actor, name, args: actor == ACTOR and name == "ReadResource")
    doc = {"transport": {"type": "stdio", "command": "/fixture/native",
                         "args": [], "env": {"API_KEY": {"ref": "fixture/secret"}}}}
    record = {"name": "reader", "version": 1, "mount": {"type": "mcp", "connection": doc}}
    batches = []
    def records(refs):
        batches.append(list(refs))
        return {REF: record}
    monkeypatch.setattr(projection.tool_store, "get_tools", records)

    class Resource:
        version = 1
        error = None
        reads = 0
        def resolve(self, address, *, actor):
            assert actor == ACTOR and address == "fixture/secret"
            if self.error:
                raise self.error
            return {"exists": True, "record": {"version": 1}, "file_reference": {"relative_path": "secret"},
                    "content_mtime_ns": self.version}
        def read_content(self, address, *, actor):
            self.reads += 1
            return f"only-in-memory-{self.version}".encode(), "text/plain", self.resolve(address, actor=actor)
    resource = Resource()
    monkeypatch.setattr(projection, "get_resource_service", lambda: resource)
    options = {"native_mcp_refs": [REF], "runtime_settings": {"capability_config": {"tools": [{"ref": REF, "required": True}]}}}
    def project(): return projection.projected_mcp(ACTOR, "codex", options)
    first = project()
    assert first["servers"][0]["required"] and first["servers"][0]["transport"]["env"] == {"API_KEY": "only-in-memory-1"}
    assert project() == first and resource.reads == 1
    resource.version += 1
    second = project()
    assert second["fingerprint"] != first["fingerprint"]
    resource.error = ResourceServiceUnavailable("synthetic outage")
    stale = project()
    assert stale["fingerprint"] == second["fingerprint"] and stale["observations"][0]["reason"] == "credential_unavailable"
    assert "only-in-memory" not in str((options, stale["fingerprint"], stale["observations"], record))
    resource.error = PermissionError()
    assert not project()["servers"]
    resource.error = ResourceServiceUnavailable("outage after revocation")
    assert not project()["servers"]
    assert batches == [[REF]] * 6


def test_latest_native_status_filters_secrets_and_scopes_the_read(monkeypatch):
    from management_portal import permission_system
    from management_portal.execution import execution_inputs; from management_portal.execution.resident import mcp_observations
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.service_rpc import execution_tool_observations

    store, scheduler = get_agent_data_store(), Scheduler()
    request = ExecutionRequest.new(actor="synthetic-user", agent_id=ACTOR, prompt="test",
                                   service_type="agent_session", provider="codex", operation="turn",
                                   session=SessionOptions(backend_route_id="one"))
    store.reserve_execution(execution_id=request.execution_id, agent_id=ACTOR,
                            actor_ref=request.actor, provider=request.provider)
    execution_inputs.attach(store, request.execution_id, [{"role": "primary", "message_id": "msg_fixture"}])
    scheduler.submit(request)
    assembly = {"observations": [{"ref": REF, "observation": "unknown", "reason": "credential_unavailable"}]}
    ready = {"ref": REF, "observation": "found", "reason": "mcp_startup_ready"}
    active = SimpleNamespace(capability_assembly=assembly)
    for reason in ("mcp_starting", "mcp_ready"):
        row = mcp_observations.observation({"ref": REF, "observation": "found", "reason": reason, "log": "private"})
        assert mcp_observations.record(active, row)
    assert not mcp_observations.record(active, ready)
    assembly = active.capability_assembly
    assert assembly["observations"] == [{"ref": REF, "observation": "unknown", "reason": "credential_unavailable"}, ready]
    with scheduler.changes.connect() as connection:
        connection.execute("UPDATE executions SET checkpoint_json=%s WHERE execution_id=%s",
                           (json.dumps({"capability_assembly": assembly, "private": "private"}), request.execution_id))
    server = SimpleNamespace(agent_data=store, scheduler=scheduler)
    monkeypatch.setattr(permission_system, "allows", lambda actor, instruction, args:
                        actor == "reader" and instruction == "GetResidentSettings" and args == {"resident_id": ACTOR})
    assert execution_tool_observations(server, {"actor": "reader", "resident_id": ACTOR}) == assembly
    with pytest.raises(PermissionError):
        execution_tool_observations(server, {"actor": "other", "resident_id": ACTOR})
    assert scheduler.views.tool_observations(request.execution_id, "resident_other") == []


def test_direct_session_command_reads_enabled_native_mounts_in_one_batch(monkeypatch):
    builtin, disabled = "tool_000000000002", "tool_000000000003"
    settings = {"capability_config": {"tools": [{"ref": REF}, {"ref": builtin}, {"ref": disabled, "enabled": False}]}}
    calls = []
    def records(refs):
        calls.append(refs)
        return {REF: {"name": "fixture", "version": 1, "mount": {"type": "mcp", "connection": {
            "transport": {"type": "stdio", "command": "fixture"}}}}, builtin: {"mount": {"type": "builtin"}}}
    monkeypatch.setattr(projection.tool_store, "get_tools", records)
    direct = projection.projected_mcp(ACTOR, "dsh", {"runtime_settings": settings})
    assembled = projection.projected_mcp(ACTOR, "dsh", {"runtime_settings": settings, "native_mcp_refs": [REF]})
    assert direct == assembled and [s["ref"] for s in direct["servers"]] == [REF]
    assert calls == [[REF, builtin], [REF]]


def test_partial_credential_rotation_preserves_last_complete_configuration(monkeypatch):
    monkeypatch.setattr(projection.permission_system, "allows", lambda actor, name, args: actor == ACTOR and name == "ReadResource")
    refs = {"USER": {"ref": "test/user"}, "KEY": {"ref": "test/key"}}
    options = {"native_mcp_refs": [REF]}
    record = {"name": "pair", "version": 23, "mount": {"type": "mcp", "connection": {
        "transport": {"type": "stdio", "command": "fixture", "env": refs}}}}
    monkeypatch.setattr(projection.tool_store, "get_tools", lambda refs: {REF: record})
    versions = {"test/user": 1, "test/key": 1}
    class Resource:
        def resolve(self, address, *, actor):
            value = versions[address]
            if isinstance(value, Exception):
                raise value
            return {"version": value}
        def read_content(self, address, *, actor):
            return str(versions[address]).encode(), "text/plain", self.resolve(address, actor=actor)
    monkeypatch.setattr(projection, "get_resource_service", Resource)
    first = projection.projected_mcp(ACTOR, "claude", options)
    versions.update({"test/user": 2, "test/key": TimeoutError()})
    stale = projection.projected_mcp(ACTOR, "claude", options)
    assert stale["servers"] == first["servers"] and stale["fingerprint"] == first["fingerprint"]
    assert stale["observations"][0]["reason"] == "credential_unavailable"
    versions["test/user"] = PermissionError()
    assert not projection.projected_mcp(ACTOR, "claude", options)["servers"]
    versions["test/user"] = 2
    assert not projection.projected_mcp(ACTOR, "claude", options)["servers"]


def test_settings_observations_follow_authorized_runtime_target(monkeypatch):
    from management_portal.execution.resident import tool_settings_projection as resident_tool_settings_projection
    from management_portal.society_service import execution_client
    from management_portal.society_service.isa.residents import _runtime_settings_result
    from unittest.mock import Mock

    other = "tool_000000000002"
    ready = {"ref": REF, "observation": "found", "reason": "mcp_startup_ready"}
    reader = Mock(return_value=[ready, {**ready, "ref": other}])
    monkeypatch.setattr(execution_client, "service", lambda: SimpleNamespace(tool_observations=reader))
    monkeypatch.setattr(resident_tool_settings_projection, "tool_settings_projection", lambda settings: {})
    result = {"runtime_settings": {"capability_config": {"tools": [{"ref": REF}, {"ref": other, "enabled": False}]}},
              "runtime_settings_resident_id": ACTOR}
    assert _runtime_settings_result(result, "reader")["application"]["observations"] == [ready]
    reader.assert_called_once_with(ACTOR, actor="reader")
    assert "observations" not in _runtime_settings_result({**result, "runtime_settings_resident_id": ""}, "reader")["application"]
    reader.assert_called_once()


def test_folder_credential_rotation_and_read_denial(folders, monkeypatch):
    from tests.support.folder_file_addresses_test_support import RESIDENT
    address = f"{RESIDENT}/file/notes/plan.md"
    path = folders.resident / "notes" / "plan.md"
    options = {"native_mcp_refs": [REF]}
    connection = {"transport": {"type": "streamable_http", "url": "https://example.invalid/service",
                               "headers": {"X-Fixture": {"ref": address}}}}
    monkeypatch.setattr(projection, "get_resource_service", lambda: folders.service)
    monkeypatch.setattr(projection.tool_store, "get_tools", lambda refs: {
        REF: {"name": "http", "version": 27, "mount": {"type": "mcp", "connection": connection}}})
    def project():
        return projection.projected_mcp(RESIDENT, "opencode", options)
    path.write_text("synthetic-before")
    first = project()
    assert first["servers"][0]["transport"]["headers"]["X-Fixture"] == "synthetic-before"
    path.write_text("synthetic-rotated")
    next_value = project()
    assert next_value["fingerprint"] != first["fingerprint"]
    assert next_value["servers"][0]["transport"]["headers"]["X-Fixture"] == "synthetic-rotated"
    original = projection.permission_system.allows
    monkeypatch.setattr(projection.permission_system, "allows",
                        lambda actor, name, args: False if name == "ReadResource" else original(actor, name, args))
    assert project()["servers"] == []
