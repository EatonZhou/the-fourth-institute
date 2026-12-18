"""Portal response size and real-time delivery.

:module: platform.core
:design: decision_ecf0f2b2de28
"""
import asyncio
import gzip
import json
import zlib
from unittest.mock import patch

from management_portal.web import asgi, web_read_caches
from tests.support.portal_asgi_test_support import _browser_request, _request


def test_usage_snapshot_transfer(isolated_portal_case):
    """相同版本只带刷新状态，旧版本完整返回。普通指令按客户端能力压缩。"""
    def fetch(encoding, **arguments):
        request = _browser_request(
            "/api/instructions/execute", method="POST", headers={
                "Host": "testserver", "Origin": "http://testserver",
                "Content-Type": "application/json", "Accept-Encoding": encoding,
            }, body=json.dumps({"instruction": "GetAgentUsageSummary", "arguments": arguments}).encode(),
        )
        response = asyncio.run(asgi.instruction_execute(request))
        assert response.status_code == 200
        assert response.headers["vary"] == "Accept-Encoding"
        assert int(response.headers["content-length"]) == len(response.body)
        return response

    snapshot = {
        "actor": "alice", "snapshot_version": 74, "status": "partial",
        "windows": {"today": {"total_tokens": 2000}}, "refreshing": True,
        "chart_series": {"today": [{"label": "示例", "tokens": 50}] * 40},
        "scopes": [{"account_id": "fixture"}] * 100,
        "refresh_error": "retry", "manual_refresh_skipped": True, "manual_refresh_retry_after_seconds": 21,
    }
    with isolated_portal_case(), patch.object(
        web_read_caches.agent_status_backend, "get_token_usage_summary", return_value=snapshot,
    ) as usage:
        plain = fetch("br, gzip;q=0")
        assert "content-encoding" not in plain.headers
        assert json.loads(plain.body)["result"] == snapshot
        full = fetch("gzip, br", known_snapshot_version=70)
        assert full.headers["content-encoding"] == "gzip"
        assert json.loads(gzip.decompress(full.body))["result"] == snapshot
        assert len(full.body) < len(plain.body)
        current = fetch("gzip", known_snapshot_version=74, refresh=True)
        usage.assert_called_with("alice", force_refresh=True)
        assert "content-encoding" not in current.headers
        assert json.loads(current.body)["result"] == {
            **{k: v for k, v in snapshot.items() if k not in {"windows", "chart_series", "scopes"}},
            "not_modified": True,
        }


def test_each_compressed_event_is_available_immediately():
    """每个事件都可立即解码，取消订阅释放事件源，正常结束写出完整 gzip。"""
    async def exercise():
        closed = []

        async def events():
            try:
                yield asgi._sse("portal-ready", {"snapshot_required": True})
                yield asgi._sse("portal-change", {"changed": {"resident": ["测试"] * 100}})
            finally:
                closed.append(True)

        def response(encoding):
            return asgi._event_response(_request("/api/events", headers={"Accept-Encoding": encoding}), events())

        plain = response("gzip;q=0")
        assert "content-encoding" not in plain.headers
        expected = [data async for data in plain.body_iterator]
        zipped = response("gzip")
        assert zipped.headers["content-encoding"] == "gzip"
        assert zipped.headers["x-accel-buffering"] == "no"
        assert "no-store" in zipped.headers["cache-control"]
        reader = zlib.decompressobj(16 + zlib.MAX_WBITS)
        for event in expected:
            assert reader.decompress(await anext(zipped.body_iterator)) == event
        assert reader.decompress(b"".join([data async for data in zipped.body_iterator])) == b""
        assert reader.eof
        interrupted = response("gzip")
        await anext(interrupted.body_iterator)
        await interrupted.body_iterator.aclose()
        assert len(closed) == 3

    asyncio.run(exercise())
