"""
:module: platform.core
"""
from __future__ import annotations

import http.client
import threading
from contextlib import closing, contextmanager
from functools import partial
from http.server import ThreadingHTTPServer

from management_portal.web import serve_management_portal as portal
from management_portal.identity.portal_session_auth import session_cookie_name
from management_portal import resources
from tests.support.permission_test_support import Permissions, portal_admin


class _QuietHandler(portal.Handler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args) -> None:
        return


@contextmanager
def _portal_server(resolve_session=None):
    handler = partial(_QuietHandler, resolve_session=resolve_session)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _head(server: ThreadingHTTPServer, path: str) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection(
        "127.0.0.1",
        server.server_address[1],
        timeout=5,
    )
    try:
        connection.request("HEAD", path)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_unauthenticated_head_uses_the_get_authentication_dispatch_contracts(subtests, isolated_portal_case):
    """未登录的 HEAD 请求与 GET 一样跳转登录页，公开路由返回 200 且无响应体"""
    with subtests.test(contract='test_unauthenticated_head_uses_the_get_authentication_dispatch'), isolated_portal_case() as case_path:
        with _portal_server() as server:
            for path in ('/', '/index.html', '/settings'):
                status, headers, body = _head(server, path)
                assert status == 302, path
                assert headers['Location'] == '/login', path
                assert 'Last-Modified' not in headers, path
                assert body == b'', path
    with subtests.test(contract='test_public_head_routes_keep_their_get_visibility_without_a_body'), isolated_portal_case() as case_path:
        with _portal_server() as server:
            for path in ('/login', '/join', '/api/health', '/static/portal_theme.js'):
                status, _headers, body = _head(server, path)
                assert status == 200, path
                assert body == b'', path
                if path == '/join':
                    assert 'no-store' in _headers['Cache-Control']
                    assert _headers['Referrer-Policy'] == 'no-referrer'


def test_head_session_identity_is_scoped_to_each_request(monkeypatch, isolated_portal_case):
    """持久连接上的普通用户、管理员和匿名 HEAD 各自判定身份，始终无响应体。"""
    with isolated_portal_case():
        Permissions.account("alice")
        portal_admin("operator")
        def open_content(address, *, actor):
            if actor != "operator":
                raise PermissionError("Private resource")
            return b"resource body", "text/plain", {}

        monkeypatch.setattr(resources.get_resource_service(), "open_content", open_content)
        tokens = []

        def resolve(token: str) -> str | None:
            tokens.append(token)
            return {"normal": "alice", "admin": "operator"}.get(token)

        with _portal_server(resolve) as server, closing(http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=5,
        )) as connection:
            connection.connect()
            socket = connection.sock
            for token, status in (("normal", 403), ("admin", 200), ("expired", 401), ("", 401)):
                headers = {"Cookie": f"{session_cookie_name()}={token}"} if token else {}
                connection.request("HEAD", "/api/resources/content?address=article_111111111111", headers=headers)
                response = connection.getresponse()
                assert response.status == status
                assert response.read() == b""
                assert connection.sock is socket

        assert tokens == ["normal", "admin", "expired"]
