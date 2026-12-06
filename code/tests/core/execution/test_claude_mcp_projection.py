"""Claude's native MCP configuration, startup observation and capability negotiation.

:module: execution.providers
"""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from management_portal.execution.providers.claude_code_client import ClaudeCodeClient, ClaudeCodeError
from tests.support.claude_sdk_support import load_claude_module

daemon = load_claude_module("claude_code_daemon")


def server(name, transport, **options):
    return {"ref": "ref_" + name, "name": name, "transport": transport, "required": False,
            "startup_timeout_seconds": 120, **options}


def test_cli_configuration_keeps_credentials_out_of_arguments_and_signature(tmp_path, capsys):
    local = server("agent", {"type": "stdio", "command": "fixture", "args": ["arg"],
                             "env": {"TOKEN": "local-synthetic"}})
    remote = server("query", {"type": "streamable_http", "url": "http://fixture.local/mcp",
                              "headers": {"Authorization": "remote-synthetic"}}, tool_timeout_seconds=2.5)
    params = {"mcp_servers": [remote, local], "mcp_fingerprint": "a"}
    options = daemon._agent_options(params, model="m", effort="", cwd=tmp_path, session_id="",
                                    permission_mode="dontAsk", env={}, bridge=daemon.ClaudeToolBridge([]))
    assert options.strict_mcp_config
    assert {"mcp__agent", "mcp__query"}.issubset(options.allowed_tools)
    assert options.mcp_servers == {
        "agent": {"type": "stdio", "command": "fixture", "args": ["arg"],
                  "env": {"TOKEN": "${PORTAL_MCP_0_0}"}},
        "query": {"type": "http", "url": "http://fixture.local/mcp", "timeout": 2500,
                  "headers": {"Authorization": "${PORTAL_MCP_1_0}"}},
    }
    assert options.env["MCP_TIMEOUT"] == "120000"
    assert options.env["PORTAL_MCP_0_0"] == "local-synthetic"
    assert options.env["PORTAL_MCP_1_0"] == "remote-synthetic"
    signature = daemon.ClaudeCodeDaemon._signature
    assert signature(params, "m") != signature({**params, "mcp_fingerprint": "b"}, "m")
    options.stderr("local-synthetic")
    assert "synthetic" not in repr(signature(params, "m")) + capsys.readouterr().out


def test_required_startup_and_optional_timeout_share_one_poll_loop(monkeypatch):
    # Deterministic virtual time exercises both deadlines without running a CLI.
    now = [0.]
    async def sleep(delay):
        now[0] += delay

    async def get_status():
        return {"mcpServers": [{"name": "slow", "status": "connected" if now[0] >= 40 else "pending"}]}

    monkeypatch.setattr(daemon, "time", Mock(monotonic=lambda: now[0]))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    emit = AsyncMock()
    asyncio.run(daemon._report_mcp_startup(Mock(get_mcp_status=get_status), [
        server("slow", {}, required=True), server("optional", {})], emit))
    assert [call.args[0]["params"] for call in emit.await_args_list] == [
        {"ref": "ref_optional", "observation": "unknown", "reason": "mcp_timeout"},
        {"ref": "ref_slow", "observation": "found", "reason": "mcp_connected"},
    ]
    assert now[0] == 40


def test_status_error_text_never_crosses_observation_boundary():
    client = Mock(get_mcp_status=AsyncMock(return_value={"mcpServers": [
        {"name": "bad", "status": "failed", "error": "synthetic-sensitive-value"}]}))
    emit = AsyncMock()
    with pytest.raises(RuntimeError, match="Required Claude MCP server unavailable"):
        asyncio.run(daemon._report_mcp_startup(client, [server("bad", {}, required=True)], emit))
    assert emit.await_args.args[0]["params"]["reason"] == "mcp_failed"
    assert "synthetic" not in json.dumps(emit.await_args.args)


def test_old_daemon_observes_optional_and_rejects_required(monkeypatch):
    client = ClaudeCodeClient()
    monkeypatch.setattr(client, "health", lambda: {"capabilities": {}})
    rows = []
    projection = {"servers": [server("thirdparty", {})], "fingerprint": "example"}
    assert client._native_mcp(projection, rows.append) == {}
    assert rows == [{"ref": "ref_thirdparty", "reason": "provider_mcp_unsupported", "observation": "unknown"}]
    projection["servers"][0]["required"] = True
    with pytest.raises(ClaudeCodeError, match="provider_mcp_unsupported"):
        client._native_mcp(projection, rows.append)


def test_installed_sdk_connects_projected_stdio_before_prompt(tmp_path):
    """Read the actual CLI startup status in a disposable account without sending a model request."""
    import os
    from pathlib import Path
    import subprocess
    import sys
    from management_common.code_environment import provider_directory
    from tests.support.mcp_fixture_support import SERVER

    sdk = provider_directory() / "claude-agent-sdk-current"
    fixture = tmp_path / "fixture.py"
    fixture.write_text("import os\nassert os.environ.get('MCP_SECRET') == 'only-in-fixture'\n" + SERVER)
    row = server("fixture", {"type": "stdio", "command": sys.executable, "cwd": str(tmp_path),
                             "args": ["fixture.py", "requests.jsonl", "env"], "env": {"MCP_SECRET": "only-in-fixture"}},
                 required=True, startup_timeout_seconds=15)
    script = r"""
import asyncio, json, os, sys
from pathlib import Path
from management_portal.execution.providers import claude_code_daemon as daemon

async def main():
    row = json.loads(sys.stdin.read())
    env = {"CLAUDE_CONFIG_DIR": os.environ["HOME"], "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    options = daemon._agent_options({"mcp_servers": [row]}, model="sonnet", effort="", cwd=Path.cwd(),
                                    session_id="", permission_mode="dontAsk", env=env,
                                    bridge=daemon.ClaudeToolBridge([]))
    observations = []
    async def emit(event):
        observations.append(event["params"]["reason"])
    async with daemon.ClaudeSDKClient(options) as client:
        await daemon._report_mcp_startup(client, [row], emit)
        assert observations == ["mcp_connected"]
        status = await client.get_mcp_status()
        assert any(t["name"] == "echo" for s in status["mcpServers"] if s["name"] == "fixture" for t in s["tools"])
        argv = Path("/proc", str(client._transport._process.pid), "cmdline")
        if argv.exists():
            assert b"only-in-fixture" not in argv.read_bytes()
asyncio.run(main())
"""
    account = tmp_path / "account"
    account.mkdir()
    result = subprocess.run([str(sdk / ("Scripts/python.exe" if os.name == "nt" else "bin/python")), "-c", script],
                            input=json.dumps(row), text=True, capture_output=True, timeout=45, cwd=account,
                            env={"HOME": str(account), "PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
                                 "ANTHROPIC_API_KEY": "fixture", "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
                                 "PORTAL_INSTANCE_ROOT": os.environ["PORTAL_INSTANCE_ROOT"]})
    assert result.returncode == 0, result.stderr


def test_turn_and_compaction_project_at_execution_without_changing_request(monkeypatch):
    import sys
    from types import SimpleNamespace

    from management_portal.execution.providers.claude.backend import ClaudeBackend
    from management_portal.execution.native.socket_backend import NativeSocketBackend

    row = server("query", {"type": "streamable_http", "url": "http://fixture/", "headers": {"key": "test-value"}})
    projection = {"servers": [row], "fingerprint": "one", "observations": []}
    project = Mock(return_value=projection)
    monkeypatch.setitem(sys.modules, 'management_portal.execution.resident.mcp_projection', SimpleNamespace(projected_mcp=project))

    def invoke(backend, invocation, context):
        options = backend.compaction_options(invocation.request.runtime_options)
        assert options["mcp_projection"] is projection
        options["observe_mcp"]({"ref": row["ref"], "observation": "found", "reason": "mcp_connected"})

    monkeypatch.setattr(NativeSocketBackend, "execute", invoke)
    options = {"provider_profile": "fixture", "native_mcp_refs": [row["ref"]]}
    context = Mock()
    backend = ClaudeBackend()
    for operation in ("turn", "compact"):
        request = SimpleNamespace(metadata={"resident_id": "resident_000000000001"}, operation=operation,
                                  runtime_options=options)
        backend.execute(SimpleNamespace(request=request), context)
        project.assert_called_with(request.metadata["resident_id"], "claude", options)
        assert "test-value" not in json.dumps(options)
    assert not backend.compaction_options({})
    assert context.emit.call_count == 2


def test_client_keeps_status_separate_from_native_turn_events(monkeypatch):
    client = ClaudeCodeClient()
    monkeypatch.setattr(client, "health", lambda: {"capabilities": {"native_mcp": True}})
    row = server("fixture", {"type": "stdio", "command": "probe"})
    observation = {"ref": row["ref"], "observation": "found", "reason": "mcp_connected"}
    native_event = {"method": "turn/started", "params": {}}

    def request(method, params, *, event_callback, **kwargs):
        assert method == "turn/run" and params["mcp_servers"] == [row] and params["mcp_fingerprint"] == "a"
        event_callback({"method": "resident_mcp_observation", "params": observation})
        event_callback(native_event)
        return {}

    monkeypatch.setattr(client, "_request", request)
    observations, events = [], []
    client.run_turn(session_key="key", session_id="", prompt="p", cwd=".", config_dir=".", provider_profile="",
                    model="", is_owner=False, mcp_projection={"servers": [row], "fingerprint": "a"},
                    observe_mcp=observations.append, event_callback=events.append)
    assert observations == [observation]
    assert events == [native_event]


def test_identity_only_session_does_not_require_capability_probe(monkeypatch):
    client = ClaudeCodeClient()
    identity = {'PORTAL_RESIDENT_ID': 'resident_0123456789ab', 'PORTAL_LINEAGE_ID': 'lineage_0123456789ab'}
    monkeypatch.setattr(client, 'health', lambda: pytest.fail('identity-only session probed account health'))
    assert client._resident_environment(identity) == identity
