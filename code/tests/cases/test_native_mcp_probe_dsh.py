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

from management_portal import dsh_client
from management_portal.execution import isa
from tests.cases.mcp_fixture_support import connection
from tests.cases.native_mcp_probe_support import anthropic_tool_model, required_provider_entry
from tests.cases.test_api_key_harnesses import _account, _call


@pytest.mark.empty_execution_registrations
@pytest.mark.parametrize("slow", [False, True], ids=["connected", "slow"])
def test_profile_patch_registers_a_native_mcp_tool(
    tmp_path, monkeypatch, installed_provider_paths, connection, slow,
):
    """DSH 读取手写的 profile 增量，并通过本地模型回执执行 MCP，而非内置工具。"""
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

    def write_fixture_patch(path, text, *args, **kwargs):
        if path == profile:
            [patch] = yaml.safe_load(text)
            patch["insert"].append(row)
            text = yaml.safe_dump([patch], sort_keys=False)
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
            result = client.run_turn(
                turn_id=turn_id, provider_profile=account["route_id"], cwd=str(tmp_path), model=model,
                prompt="Call the fixture tool.", is_owner=True, permission_profile="owner",
                allow_subagents=False, resident_environment={"PORTAL_RESIDENT_ID": "resident_123456789abc",
                                                             "PORTAL_LINEAGE_ID": "lineage_123456789abc"})
            assert "NATIVE_MCP_OK" in result.response
            if slow:
                assert time.monotonic() - started < 75, "DSH did not become ready within its startup budget"
        finally:
            client.close_session("fixture", session_id)
    requests = [request for request in records if request.get("stream")]
    if slow:
        assert tool_name not in {tool["name"] for tool in requests[0]["tools"]}
    else:
        assert tool_name in {tool["name"] for tool in requests[0]["tools"]}
        assert token in json.dumps(requests[1]["messages"])
        rpc = [json.loads(line) for line in connection[1].read_text().splitlines()]
        methods = [message["method"] for message in rpc]
        assert methods.index("initialize") < methods.index("tools/list") < methods.index("tools/call")
        assert rpc[methods.index("tools/call")]["params"]["name"] == "echo"
