"""使用已安装的 OpenCode 验证本地和 Streamable HTTP MCP 注册。

:module: execution.providers
:risk: no-external-side-effects
"""
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request

from tests.support.mcp_fixture_support import connection, native_http_server, http_server
from tests.support.native_mcp_probe_support import required_provider_entry


def test_native_server_can_register_and_disconnect_mcp(tmp_path, installed_provider_paths, connection, native_http_server):
    """真实 OpenCode 接受两种原生连接描述，并断开由它启动的本地进程。"""
    _assert_native_mcp_registration(tmp_path, installed_provider_paths, connection, native_http_server, startup_delay=0)


def test_native_server_supports_a_slow_mcp_start(tmp_path, installed_provider_paths, connection, native_http_server):
    """真实 OpenCode 能在原生启动预算内连接需要 40 秒的 stdio 服务。"""
    _assert_native_mcp_registration(tmp_path, installed_provider_paths, connection, native_http_server, startup_delay=40)


def _assert_native_mcp_registration(tmp_path, installed_provider_paths, connection, native_http_server, *, startup_delay):
    binary = required_provider_entry(installed_provider_paths, "opencode")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"

    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, method="GET", data=None, timeout=8):
        payload = json.dumps(data).encode() if data is not None else None
        message = urllib.request.Request(origin + path, data=payload, method=method,
                                         headers={"Content-Type": "application/json"})
        with local.open(message, timeout=timeout) as response:
            return json.load(response)

    env = {
        "PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8",
        "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_SHARE": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1", "OPENCODE_DB": str(tmp_path / "open.db"),
        "OPENCODE_CONFIG_CONTENT": '{"autoupdate":false,"share":"disabled","snapshot":false,"enabled_providers":[]}',
        "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    for directory in ("CONFIG", "DATA", "STATE", "CACHE"):
        env[f"XDG_{directory}_HOME"] = str(tmp_path / directory.lower())
    stream_url, remote = native_http_server
    marker = "synthetic-opencode-mcp-header"
    doc, log = connection
    transport = doc["transport"]
    with (tmp_path / "opencode.log").open("w+") as console:
        with subprocess.Popen([str(binary), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                              cwd=tmp_path, env=env, stdout=console, stderr=subprocess.STDOUT) as process:
            try:
                deadline = time.monotonic() + 35  # Same cold-start allowance as the provider candidate probe.
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if request("/global/health", timeout=1)["healthy"]:
                            break
                    except (urllib.error.URLError, TimeoutError):
                        time.sleep(0.05)
                else:
                    console.seek(0)
                    reason = f"exited with {process.returncode}" if process.poll() is not None else "not ready after 35s"
                    raise AssertionError(f"OpenCode health probe: {reason}; log: {console.read()}")
                request("/mcp", "POST", {"name": "fixture_local", "config": {
                    "type": "local", "command": [transport["command"], *transport["args"]],
                    "environment": {"PORTAL_MCP_FIXTURE_START_DELAY": str(startup_delay)},
                    "timeout": 120000}}, timeout=130)
                request("/mcp", "POST", {"name": "fixture_remote", "config": {
                    "type": "remote", "url": stream_url, "oauth": False,
                    "headers": {"X-MCP-Fixture": marker}}})
                status = request("/mcp")
                assert status["fixture_local"]["status"] == "connected", status["fixture_local"]
                assert status["fixture_remote"]["status"] == "connected"
                assert log.is_file()
                pid = int(log.with_name(log.name + ".pid").read_text())
                assert any(message.get("method") == "tools/list" for message in remote["messages"])
                assert remote["headers"] and all(
                    next((value for key, value in headers.items() if key.lower() == "x-mcp-fixture"), None) == marker
                    for headers in remote["headers"]
                ), "The native HTTP requests must carry the configured fixture header"
                assert request("/mcp/fixture_local/disconnect", "POST") is True
                assert request("/mcp")["fixture_local"]["status"] == "disabled"
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError("Disconnected OpenCode MCP process is still running")
            finally:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
