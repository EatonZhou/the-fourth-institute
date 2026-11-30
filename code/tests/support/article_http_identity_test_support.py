"""A loopback Article HTTP server with the formal request-session resolver."""
from functools import partial
from http.server import ThreadingHTTPServer
from secrets import token_urlsafe
from threading import Thread
from urllib.request import Request

import pytest

from management_portal.identity.portal_session_auth import session_cookie_name
from management_portal.web.serve_management_portal import Handler


@pytest.fixture
def article_http():
    tokens = {}
    actors = {}
    handler = partial(Handler, resolve_session=tokens.get)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(path, *, actor=None, data=None, headers=None):
            headers = dict(headers or {})
            if actor:
                token = actors.setdefault(actor, token_urlsafe(24))
                tokens[token] = actor
                headers["Cookie"] = f"{session_cookie_name()}={token}"
            return Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, headers=headers)

        try:
            yield request
        finally:
            server.shutdown()
            thread.join(timeout=5)
