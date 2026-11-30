"""Shared test fixtures for resource portal routes."""

from __future__ import annotations
from functools import partial
from tests.support.security_http_support import session_resolver
import threading
from http.server import ThreadingHTTPServer
from management_portal.web import serve_management_portal


class _QuietHandler(serve_management_portal.Handler):
    def log_message(self, _format: str, *_args: object) -> None:
        return


def _server(actor=None) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    handler = _QuietHandler if actor is None else partial(_QuietHandler, resolve_session=session_resolver(actor))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_address[1]}"
