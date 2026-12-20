"""
:module: security.network-boundary
"""
from __future__ import annotations

from tests.support.security_http_support import session_handler, session_headers
from management_portal.web import http_agent_workbench
import http.client
import json
from types import SimpleNamespace

from tests.support.security_http_support import server as _server

import pytest

from management_portal.web import http_terminal
from management_portal.web import serve_management_portal as portal
from management_portal.web import http_auth


class _QuietHandler(portal.Handler):
    def log_message(self, _format: str, *_args: object) -> None:
        return




@pytest.mark.parametrize("terminal_prefix", ["/api/agent-workbench/local-terminal", "/api/terminal"])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        (
            "POST",
            "/api/agent-workbench/local-terminal/start",
            {"session_id": "[SECURITY-TEST:run_20260825_first_batch50_extension]terminal", "device_id": "device_aaaaaaaaaaaa"},
        ),
        (
            "GET",
            "/api/agent-workbench/local-terminal/read?session_id=test",
            None,
        ),
        (
            "POST",
            "/api/agent-workbench/local-terminal/input",
            {"session_id": "test", "input": "fixture"},
        ),
        (
            "POST",
            "/api/agent-workbench/local-terminal/control",
            {"session_id": "test", "action": "close"},
        ),
    ],
)
def test_terminal_routes_use_selected_policy_for_scoped_users(
    terminal_prefix: str,
    method: str,
    path: str,
    body: dict | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已登录用户经两组终端路由到达终端后端的启动、读取、输入和控制；能否打开由后端按 CreateTerminal 判定"""
    calls: list[str] = []
    path = path.replace("/api/agent-workbench/local-terminal", terminal_prefix)
    def backend(actor: str, *_args: object, **_kwargs: object) -> dict:
        assert actor == "bob"
        calls.append("backend")
        return {}

    fake_backend = SimpleNamespace(
        open_terminal=backend,
        read_terminal=backend,
        write_terminal=backend,
        control_terminal=backend,
    )
    # /api/agent-workbench/local-terminal and /api/terminal each reach the backend through their own adapter.
    monkeypatch.setattr(http_agent_workbench, "local_terminal_backend", fake_backend)
    monkeypatch.setattr(http_terminal, "local_terminal_backend", fake_backend)
    encoded = json.dumps(body or {}).encode("utf-8") if body is not None else b""
    with _server(session_handler(_QuietHandler, "bob")) as server:
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            server.server_address[1],
            timeout=5,
        )
        try:
            connection.request(
                method,
                path,
                body=encoded,
                headers={**session_headers(), **({"Content-Type": "application/json"} if body is not None else {})},
            )
            response = connection.getresponse()
            response_body = response.read()
        finally:
            connection.close()

    assert response.status == 200, response_body
    assert calls == ["backend"]








@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("terminal_prefix", ["/api/agent-workbench/local-terminal", "/api/terminal"])
def test_terminal_a_still_requires_login(method, terminal_prefix, monkeypatch):
    """Terminal 统一授权与会话隔离

    验证 A 下所有已登录 User 可使用本机与设备终端，B 保留入口限制，每次访问均按当前调用者的目标权限判断。
    """
    monkeypatch.setattr(http_auth, "_check_session", lambda _handler: False)
    with _server(_QuietHandler) as server:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            connection.request(method, terminal_prefix + ("/read" if method == "GET" else "/start"))
            response = connection.getresponse()
            response.read()
        finally:
            connection.close()
    assert response.status == 401  # API routes answer 401; only pages redirect to login


@pytest.mark.parametrize("operation", ["read", "input", "control"])
def test_terminal_refuses_sessions_without_target_permission(operation, monkeypatch):
    """Terminal 统一授权与会话隔离

    验证 A 下所有已登录 User 可使用本机与设备终端，B 保留入口限制，每次访问均按当前调用者的目标权限判断。
    """
    from management_portal.web import local_terminal_backend

    monkeypatch.setattr(local_terminal_backend, "_cleanup_locked", lambda: None)
    monkeypatch.setattr("management_portal.permission_system.allows", lambda *a: False)
    monkeypatch.setattr(local_terminal_backend, "_SESSIONS", {"other-user": SimpleNamespace(actor="sample_admin", device_id="")})
    with pytest.raises(KeyError, match="terminal session not found"):
        if operation == "read":
            local_terminal_backend.read_terminal("sample_reader", "other-user")
        elif operation == "input":
            local_terminal_backend.write_terminal("sample_reader", "other-user", "whoami")
        else:
            local_terminal_backend.control_terminal("sample_reader", "other-user", "close")


def test_terminal_cross_actor_grant_and_revocation(monkeypatch):
    """跨主体访问会话按当前权限判断，撤销后立即失效。"""
    from management_portal.web import local_terminal_backend as backend

    session = SimpleNamespace(actor="alice", device_id="")
    grants = {"bob"}
    monkeypatch.setattr("management_portal.permission_system.allows",
                        lambda actor, action, args: actor in grants and action == "CreateTerminal")
    assert backend._session_allowed(session, "bob")
    grants.clear()
    assert not backend._session_allowed(session, "bob")
