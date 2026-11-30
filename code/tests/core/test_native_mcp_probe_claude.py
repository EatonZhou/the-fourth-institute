"""使用已安装的 Claude Code 和本地假模型验证原生 MCP。

:module: execution.providers
:risk: no-external-side-effects
"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.support.credential_scan_support import assert_credential_absent
from tests.support.mcp_fixture_support import connection, native_http_server, http_server
from tests.support.native_mcp_probe_support import anthropic_tool_model, required_provider_entry


@pytest.mark.parametrize("transport_kind,startup_delay", [
    ("stdio", 0), ("stdio", 40), ("stdio", 90), ("http", 0),
], ids=["immediate", "slow", "slow-90", "http"])
def test_strict_mcp_tool_runs_in_dont_ask_mode(
    tmp_path, installed_provider_paths, connection, native_http_server, transport_kind, startup_delay,
):
    """真实 Claude 只发现当前 MCP 工具，且在无需审批时执行一次本地工具。"""
    binary = required_provider_entry(installed_provider_paths, "claude")
    transport = connection[0]["transport"]
    account_dir = tmp_path / "account"
    account_dir.mkdir()
    (account_dir / ".claude.json").write_text(json.dumps({"mcpServers": {"preexisting": {
        "type": "stdio", "command": transport["command"], "args": transport["args"],
    }}}))
    config = tmp_path / "mcp.json"
    server = {
        "type": "stdio", "command": transport["command"],
        "args": [*transport["args"][:-1], "probe-env"],
        "env": {"PORTAL_MCP_FIXTURE_TOKEN": "${FIXTURE_TEST_TOKEN}",
                "PORTAL_MCP_FIXTURE_START_DELAY": str(startup_delay)},
    }
    url, http_record = native_http_server
    if transport_kind == "http":
        server = {
            "type": "http", "url": url,
            "headers": {"X-MCP-Fixture": "${FIXTURE_TEST_TOKEN}"},
        }
    config.write_text(json.dumps({"mcpServers": {"probe": server}}))
    tool_name = "mcp__probe__echo"
    token = "synthetic-claude-mcp-value"
    with anthropic_tool_model(tool_name, "argument-not-environment") as (url, records):
        env = {
            "PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8",
            "CLAUDE_CONFIG_DIR": str(account_dir), "ANTHROPIC_API_KEY": "fixture-key", "ANTHROPIC_BASE_URL": url,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NO_PROXY": "127.0.0.1,localhost",
            "FIXTURE_TEST_TOKEN": token, "MCP_TIMEOUT": "120000",
        }
        with subprocess.Popen(
            [str(binary), "--bare", "-p", "Call the fixture tool.", "--output-format", "stream-json",
             "--verbose", "--model", "claude-sonnet-4-6", "--no-session-persistence", "--mcp-config",
             str(config), "--strict-mcp-config", "--tools", "", "--allowedTools", tool_name,
             "--permission-mode", "dontAsk"],
            env=env, cwd=tmp_path, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as cli:
            try:
                argv = (Path(f"/proc/{cli.pid}/cmdline").read_bytes() if sys.platform.startswith("linux")
                        else "\0".join(cli.args))
                assert_credential_absent(token, {"Claude command line": argv})
                stdout, stderr = cli.communicate(timeout=135)
            finally:
                if cli.poll() is None:
                    cli.kill()
    assert cli.returncode == 0, stderr
    assert "NATIVE_MCP_OK" in stdout
    requests = [request for request in records if request.get("stream")]
    assert len(requests) == 2
    # The allowlist controls execution; Claude can still advertise the
    # other discovered tool from this same server to the model.
    assert {tool["name"] for tool in requests[0]["tools"]} == {tool_name, "mcp__probe__unselected"}
    returned = [block for message in requests[1]["messages"] if isinstance(message.get("content"), list)
                for block in message["content"] if block.get("type") == "tool_result"]
    assert len(returned) == 1 and not returned[0].get("is_error")
    if transport_kind == "http":
        assert "called" in json.dumps(returned[0]["content"])
        assert any(message.get("method") == "tools/call" for message in http_record["messages"])
        assert http_record["headers"] and all(
            next((value for key, value in headers.items() if key.lower() == "x-mcp-fixture"), None) == token
            for headers in http_record["headers"]
        ), "The native HTTP requests must carry the resolved fixture header"
    else:
        assert token in json.dumps(returned[0]["content"])
    assert_credential_absent(token, {"Claude MCP config": config.read_bytes(), "Claude stderr": stderr})
