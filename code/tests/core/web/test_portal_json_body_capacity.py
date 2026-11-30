"""
:module: security.network-boundary
"""
from __future__ import annotations

from tests.support.portal_json_body_capacity_test_support import _ResponseHarness
import json
from io import BytesIO


from management_portal.web import serve_management_portal as portal
from management_portal.web import http_request_body




def test_default_json_body_limit_accepts_payload_larger_than_64_kib() -> None:
    """JSON 请求体的默认上限可接受超过 64 KiB 的负载"""
    body = json.dumps({"content": "x" * 70_000}).encode("utf-8")
    handler = _ResponseHarness()
    handler.headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }
    handler.rfile = BytesIO(body)

    payload = http_request_body._read_bounded_json_object(handler)

    assert payload == {"content": "x" * 70_000}

