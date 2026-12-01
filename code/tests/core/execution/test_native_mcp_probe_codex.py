"""使用已安装的 Codex 验证线程级原生 MCP 配置。

:module: execution.providers
:risk: no-external-side-effects
"""
import threading

import pytest

from management_common.portal import network as portal_network
from management_portal.execution.providers import codex_app_server_host as host
from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
from tests.support.mcp_fixture_support import connection, native_http_server, http_server
from tests.support.native_mcp_probe_support import required_provider_entry


@pytest.mark.parametrize("transport_kind,startup_delay", [
    ("stdio", 0), ("stdio", 40), ("stdio", 90), ("http", 0),
], ids=["immediate", "slow", "slow-90", "http"])
def test_thread_mcp_configuration_loads_selected_tools(
    tmp_path, monkeypatch, installed_provider_paths, connection, native_http_server, transport_kind, startup_delay,
):
    """新线程通过真实 app-server 加载 stdio MCP，工具列表遵守 allowlist。"""
    binary = required_provider_entry(installed_provider_paths, "codex")
    endpoint = tmp_path / "codex.sock"
    account = tmp_path / "account"
    spawn = host.spawn_process

    def protected_spawn(command, *, env, **kwargs):
        isolated_env = {key: env[key] for key in ("PATH", "LANG", "CODEX_HOME") if key in env}
        return spawn(command, env=isolated_env, **kwargs)

    monkeypatch.setattr(host, "spawn_process", protected_spawn)
    monkeypatch.setattr(portal_network, "saved_proxy_environment", lambda: {})
    stop, errors = threading.Event(), []
    startup_finished = threading.Event()
    publish = host._publish

    def publish_ready(descriptor, record):
        publish(descriptor, record)
        startup_finished.set()

    monkeypatch.setattr(host, "_publish", publish_ready)

    def run():
        try:
            host.run_host(endpoint, binary, account, stop)
        except Exception as error:
            errors.append(error)
        finally:
            startup_finished.set()

    worker = threading.Thread(target=run)
    client = CodexAppServerClient(endpoint, request_timeout_seconds=15)
    server = connection[0]["transport"]
    url, http_record = native_http_server
    marker = "synthetic-codex-mcp-header"
    if transport_kind == "http":
        native = {"url": url, "http_headers": {"X-MCP-Fixture": marker}}
    else:
        native = {"command": server["command"], "args": server["args"],
                  "env": {"PORTAL_MCP_FIXTURE_START_DELAY": str(startup_delay)}}
    config = {"mcp_servers": {"probe": {**native, "enabled_tools": ["echo"], "startup_timeout_sec": 120}}}
    worker.start()
    try:
        assert startup_finished.wait(110), "Codex host did not publish its endpoint"
        assert endpoint.is_file() and not errors, errors
        started = client.request("thread/start", {"cwd": str(tmp_path), "config": config}, timeout=130)
        thread_id = started["thread"]["id"]
        status = client.request("mcpServerStatus/list", {"threadId": thread_id}, timeout=130)
        servers = {item["name"]: item for item in status["data"]}
        assert set(servers) == {"probe"}
        assert set(servers["probe"]["tools"]) == {"echo"}
        if transport_kind == "http":
            assert any(message.get("method") == "tools/list" for message in http_record["messages"])
            assert http_record["headers"] and all(
                next((value for key, value in headers.items() if key.lower() == "x-mcp-fixture"), None) == marker
                for headers in http_record["headers"]
            ), "The native HTTP requests must carry the configured fixture header"
        if not startup_delay and transport_kind == "stdio":
            wrong = client.request("thread/start", {"cwd": str(tmp_path), "config": {"mcp_server": config["mcp_servers"]}})
            absent = client.request("mcpServerStatus/list", {"threadId": wrong["thread"]["id"]})
            assert absent["data"] == []
    finally:
        client.close()
        stop.set()
        worker.join(15)
    assert not worker.is_alive() and not errors, errors
