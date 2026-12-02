"""Shared test fixtures for portal asgi."""

from __future__ import annotations
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4
from urllib.parse import urlsplit
from management_portal.identity.portal_session_auth import session_cookie_name
from starlette.requests import Request


def _browser_request(path, *, username="alice", headers=None, **kwargs):
    resolver = {"fixture-session": username}.get
    app = SimpleNamespace(state=SimpleNamespace(resolve_browser_session=resolver))
    return _request(path, app=app, headers={
        "Cookie": f"{session_cookie_name()}=fixture-session",
        **(headers or {}),
    }, **kwargs)


def _request(
    path: str,
    *,
    method: str = "GET",
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    app=None,
) -> Request:
    parsed = urlsplit(path)
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {
            "type": "http.request",
            "body": body,
            "more_body": False,
        }

    scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "headers": [
                (key.lower().encode("latin-1"), value.encode("latin-1"))
                for key, value in (headers or {}).items()
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 18086),
    }
    if app is not None:
        scope["app"] = app
    return Request(scope, receive)


async def _response_body(response) -> bytes:
    return b"".join([chunk async for chunk in response.body_iterator])


def post_browser_instruction(instruction, arguments, *, username, key=None):
    """Exercise the signed-in ASGI endpoint, including admission and owner routing."""
    from management_portal.web.asgi import instruction_execute

    call = {"instruction": instruction, "arguments": arguments, "idempotency_key": key or uuid4().hex}
    request = _browser_request("/api/instructions/execute", method="POST", username=username,
                               headers={"Content-Type": "application/json"}, body=json.dumps(call).encode())
    response = asyncio.run(instruction_execute(request))
    receipt = json.loads(response.body)
    return response.status_code, receipt["result"] if receipt.get("status") == "committed" else receipt["error"]
