"""使用已安装的 DSH 验证 profile 中声明的原生 MCP 工具。

:module: execution.providers
:risk: no-external-side-effects
"""
import json
import time
from pathlib import Path
import uuid

import pytest
import yaml

from management_portal.execution.providers import dsh_client
from management_portal.execution import isa
from tests.support.credential_scan_support import assert_credential_absent
from tests.support.mcp_fixture_support import connection, http_server, native_http_server
from tests.support.native_mcp_probe_support import anthropic_tool_model, required_provider_entry
from tests.support.api_key_harnesses_test_support import _account, _call


@pytest.mark.empty_execution_registrations
@pytest.mark.parametrize("variant", ["connected", "slow", "http"])
def test_profile_patch_registers_a_native_mcp_tool(
    tmp_path, monkeypatch, installed_provider_paths, connection, native_http_server, variant,
):
    """DSH 读取手写的 profile 增量，并通过本地模型回执执行 MCP，而非内置工具。"""
    slow = variant == "slow"
    runtime = required_provider_entry(installed_provider_paths, "dsh")
    monkeypatch.setattr(dsh_client, "RUNTIME", runtime)
    monkeypatch.setattr(dsh_client, "STATE", tmp_path / "state")
    monkeypatch.setattr(dsh_client, "SOCKETS", tmp_path / "sock")
    turn_id = uuid.uuid4().hex
    session_id = dsh_client.session_id_for(turn_id)
    profile = dsh_client.STATE / session_id / "profiles/portal-resident/cordis.patch.yml"
    transport = connection[0]["transport"]
    write_text = Path.write_text
    token = "synthetic-dsh-mcp-value"
    row = {"id": "native-probe", "name": dsh_client._runtime_modules(
        {"@deepseek-ai/dsh-mcp-client"})["@deepseek-ai/dsh-mcp-client"], "config": {
        "transport": "stdio", "serverName": "probe", "command": transport["command"],
        "args": [*transport["args"][:-1], "probe-env"], "env": {
            "PORTAL_MCP_FIXTURE_TOKEN": token,
            # A successful handshake can finish after the bridge plugin mounts.
            "PORTAL_MCP_FIXTURE_START_DELAY": str(90 if slow else 1),
        },
        "startupTimeoutMs": 60000, "failOnStartupError": False,
    }}

    url, http_record = native_http_server
    placeholder = "DSH_FIXTURE_ENV_EXPRESSION"
    if variant == "http":
        row["config"] = {
            "transport": "streamable-http", "serverName": "probe", "url": url,
            "headers": {"X-MCP-Fixture": placeholder},
            "startupTimeoutMs": 60000, "failOnStartupError": False,
        }
        spawn = dsh_client.spawn_process

        def with_fixture_header(command, *, env, **kwargs):
            return spawn(command, env={**env, "PORTAL_MCP_FIXTURE_TOKEN": token}, **kwargs)

        monkeypatch.setattr(dsh_client, "spawn_process", with_fixture_header)

    def write_fixture_patch(path, text, *args, **kwargs):
        if path == profile:
            [patch] = yaml.safe_load(text)
            patch["insert"].append(row)
            text = yaml.safe_dump([patch], sort_keys=False).replace(
                placeholder, "!!js process.env.PORTAL_MCP_FIXTURE_TOKEN",
            )
        return write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_fixture_patch)
    tool_name = "mcp__probe__echo"
    model = "fixture-local"
    client = dsh_client.DshClient()
    with anthropic_tool_model(None if slow else tool_name, "argument-not-environment") as (url, records):
        _call(isa.create_model_api, api_id="native-fixture", provider="fixture", base_url=url + "/v1",
              default_model=model, secret="fixture-dsh-key",
              protocols={"anthropic_messages": {"base_url": url, "auth": "bearer"}},
              models=[{"id": model, "context_window": 32768}])
        account = _account("native-fixture-dsh", "dsh", api_id="native-fixture")
        try:
            started = time.monotonic()
            options = {
                "provider_profile": account["route_id"], "cwd": str(tmp_path), "model": model,
                "prompt": "Call the fixture tool.", "is_owner": True, "permission_profile": "owner",
                "allow_subagents": False, "resident_environment": {
                    "PORTAL_RESIDENT_ID": "resident_123456789abc",
                    "PORTAL_LINEAGE_ID": "lineage_123456789abc",
                },
            }
            result = client.run_turn(turn_id=turn_id, **options)
            assert "NATIVE_MCP_OK" in result.response
            if slow:
                assert time.monotonic() - started < 75, "DSH did not become ready within its startup budget"

        finally:
            client.close_session("fixture", session_id)
    requests = [request for request in records if request.get("stream")]
    if slow:
        assert tool_name not in {tool["name"] for tool in requests[0]["tools"]}
    elif variant == "http":
        assert {tool_name, "mcp__probe__unselected"} <= {tool["name"] for tool in requests[0]["tools"]}
        assert "called" in json.dumps(requests[-1]["messages"])
        assert any(message.get("method") == "tools/call" for message in http_record["messages"])
        assert http_record["headers"] and all(
            next((value for key, value in headers.items() if key.lower() == "x-mcp-fixture"), None) == token
            for headers in http_record["headers"]
        ), "The native HTTP requests must carry the resolved fixture header"
        assert_credential_absent(token, {"DSH profile": profile.read_bytes(),
                                         "DSH runtime log": (profile.parents[2] / "runtime.log").read_bytes()})
    else:
        assert tool_name in {tool["name"] for tool in requests[0]["tools"]}
        assert token in json.dumps(requests[-1]["messages"])
        rpc = [json.loads(line) for line in connection[1].read_text().splitlines()]
        methods = [message["method"] for message in rpc]
        assert methods.index("initialize") < methods.index("tools/list") < methods.index("tools/call")
        assert rpc[methods.index("tools/call")]["params"]["name"] == "echo"
