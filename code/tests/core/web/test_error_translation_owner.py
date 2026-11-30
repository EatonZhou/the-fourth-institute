"""Error-display ownership and unchanged protocol fields; isolated from live data."""
import asyncio
import importlib.util
import json
from pathlib import Path
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import patch
from management_portal.hatg.contracts import InstructionError, ERROR_STATUS
from management_portal.web.http_errors import normalize_json_error
from management_portal.resources.errors import GitCheckoutRequired, resource_error_http_response

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("error_localization_test", ROOT / "management_portal/web/localization.py")
localization = importlib.util.module_from_spec(spec)
spec.loader.exec_module(localization)
CATALOG = {
    "Access denied": {"zh-CN": "无访问权限", "en": "Access denied"},
    "无访问权限": {"zh-CN": "重复匹配错误", "en": "Access denied"},
    "指令名无效：{p0}": {"zh-CN": "指令名无效：{p0}", "en": "Invalid instruction: {p0}"},
    "Resource {p0} is unavailable": {"zh-CN": "资源 {p0} 暂不可用", "en": "Resource {p0} is unavailable"},
}


class ErrorTranslationOwner(unittest.TestCase):
    def test_production_sse_error_boundary(self):
        from starlette.requests import Request
        from management_portal.hatg import routing
        import management_portal.web as web
        spec = importlib.util.spec_from_file_location("management_portal.web._error_test_asgi", ROOT / "management_portal/web/asgi.py")
        app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(app)
        def stream(*args, **kwargs):
            raise InstructionError("instruction.forbidden", "Access denied", details={"p0": "{p1}</script>"})
            yield  # the real worker consumes an iterator
        async def exercise(language):
            async def receive():
                return {"type": "http.request", "body": json.dumps({"schema": "tfi.hatg-instruction.v2", "instruction": "WatchFixture", "arguments": {}}).encode()}
            request = Request({"type": "http", "method": "POST", "path": "/api/instructions/execute", "headers": [(b"x-portal-language", language.encode())], "app": SimpleNamespace(state=SimpleNamespace())}, receive)
            response = await app.instruction_execute(request)
            return b"".join([chunk async for chunk in response.body_iterator]).decode()
        with patch.object(app, "_instruction_principal", return_value=("user_fixture", "web")), patch.object(app, "_same_origin", return_value=True), patch.object(routing, "declaration_for", return_value=SimpleNamespace(streaming=True)), patch.object(routing, "stream", stream), patch.dict(sys.modules, {"management_portal.web.localization": localization}), patch.object(web, "localization", localization, create=True):
            for language, expected in [("en", "Instruction forbidden: Access denied"), ("zh-CN", "无权执行指令：Access denied"), ("original", "Access denied")]:
                wire = asyncio.run(exercise(language))
                payload = json.loads(wire.split("event: error\n", 1)[1].split("data: ", 1)[1])
                self.assertEqual(payload["message"], expected)
                self.assertEqual(payload["code"], "instruction.forbidden")
                self.assertEqual(payload["details"], {"p0": "{p1}</script>"})

    def test_display_only_and_single_interpolation(self):
        body = {"error": {"code": "instruction.owner_unavailable", "message": "Resource {p1}</script> is unavailable",
                          "details": {"message": "Access denied", "p0": "{p1}"}, "retryable": False,
                          "commit_state": "not_committed"}, "status": "failed", "parameters": {"p0": "Access denied"}}
        frozen = json.dumps(body)
        result = localization.localize_error(body, "zh-CN")
        self.assertEqual(result["error"]["message"], "指令服务暂不可用：Resource {p1}</script> is unavailable")
        self.assertEqual({**result["error"], "message": body["error"]["message"]}, body["error"])
        self.assertEqual(result["parameters"], body["parameters"])
        self.assertEqual(json.dumps(body), frozen)

    def test_real_codes_and_structured_parameters_without_text_matching(self):
        for code in ERROR_STATUS:
            failure = InstructionError(code, "arbitrary body {p0}</script>").to_dict()
            translated = localization.localize_error(failure, "en")
            self.assertTrue(translated["message"].endswith(": arbitrary body {p0}</script>"))
            self.assertEqual(translated["code"], code)
            self.assertEqual(localization.localize_error(failure, "original"), failure)
        failure = InstructionError("instruction.owner_unavailable", "connection closed", details={"owner": "{p0}</script>"}).to_dict()
        self.assertEqual(localization.localize_error(failure, "en")["message"], "Instruction service unavailable ({p0}</script>): connection closed")
        status, resource = resource_error_http_response(GitCheckoutRequired("/tmp/{p0}", message="original diagnostic"))
        self.assertEqual(status, 409)
        self.assertEqual(localization.localize_error(resource, "en")["error"], "Directory is not a Git checkout (/tmp/{p0}): original diagnostic")
        self.assertEqual(localization.error_message("", "instruction.in_progress", {}, "en"), "Instruction in progress")
        for status in (400, 401, 403, 404, 405, 409, 413, 422, 429, 500, 502, 503, 504):
            body = normalize_json_error(status, {"error": "raw body"})
            result = localization.localize_error(body, "en")
            self.assertTrue(result["message"].endswith(": raw body"))
            self.assertEqual(result["code"], body["code"])
        for code in ("unknown.code", "Access denied", None, [], {}):
            body = {"code": code, "error": "Access denied", "message": "Resource {p0} is unavailable"}
            self.assertEqual(localization.localize_error(body, "zh-CN"), body)

    def test_http_status_headers_business_content_and_original_bytes(self):
        async def exercise(status, locale, content_type=b"application/json"):
            raw = b'{"error":"Access denied","code":"permission.denied","details":{"message":"Access denied"},"parameters":{"p0":"{p1}"}}'
            events = []
            async def app(scope, receive, send):
                await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type), (b"vary", b"Origin")]})
                await send({"type": "http.response.body", "body": raw[:12], "more_body": True})
                if status == 200:
                    self.assertEqual(events[-1]["body"], raw[:12])
                await send({"type": "http.response.body", "body": raw[12:]})
            async def send(event): events.append(event)
            await localization.PortalLocaleMiddleware(app)({"type": "http", "path": "/api/instructions/execute", "headers": [(b"x-portal-language", locale.encode())]}, None, send)
            return raw, events
        raw, events = asyncio.run(exercise(403, "zh-CN"))
        body = b"".join(e.get("body", b"") for e in events)
        payload = json.loads(body)
        self.assertEqual(payload["error"], "无访问权限：Access denied")
        self.assertEqual(payload["details"], {"message": "Access denied"})
        self.assertEqual(payload["code"], "permission.denied")
        self.assertEqual(events[0]["status"], 403)
        headers = dict(events[0]["headers"])
        self.assertEqual(headers[b"content-language"], b"zh-CN")
        self.assertEqual(int(headers[b"content-length"]), len(body))
        self.assertIn(b"X-Portal-Language", headers[b"vary"])
        for status, locale, content_type in [(200, "zh-CN", b"application/json"), (403, "original", b"application/json"), (502, "en", b"text/plain")]:
            raw, events = asyncio.run(exercise(status, locale, content_type))
            self.assertEqual(b"".join(e.get("body", b"") for e in events), raw)
            self.assertNotIn(b"content-language", dict(events[0]["headers"]))


if __name__ == "__main__":
    unittest.main()
