"""Local HTTP server lifecycle shared by security contract tests."""
import urllib.request
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

@contextmanager
def server(handler):
    instance = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=2)


def session_headers():
    from management_portal.identity.portal_session_auth import session_cookie_name
    return {"Cookie": f"{session_cookie_name()}=test-session"}


def session_resolver(actor):
    return lambda token: actor if token == "test-session" else None


def session_request(actor, payload=None):
    """A fresh handler input, using the same cookie resolution as a network request."""
    from io import BytesIO
    import json
    from types import SimpleNamespace
    from management_portal.web.http_auth import bind_request_identity

    body = json.dumps(payload).encode() if payload is not None else b""
    headers = session_headers() if actor else {}
    headers.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
    request = SimpleNamespace(headers=headers, rfile=BytesIO(body))
    bind_request_identity(request, session_resolver(actor))
    return request


class _SessionCookie(urllib.request.BaseHandler):
    def http_request(self, request):
        if request.host.split(":")[0] == "127.0.0.1":
            for key, value in session_headers().items():
                request.add_unredirected_header(key, value)
        return request


session_urlopen = urllib.request.build_opener(_SessionCookie()).open


def session_handler(handler, actor):
    from functools import partial
    return partial(handler, resolve_session=session_resolver(actor))
