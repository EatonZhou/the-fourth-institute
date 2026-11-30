"""Private HTTP fixture using the production error middleware and browser clients."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit, parse_qs
from test_error_translation_owner import localization, CATALOG, ROOT, InstructionError, normalize_json_error

FIELDS = InstructionError("instruction.forbidden", "Access denied", details={"message": "Access denied", "p0": "{p1}</script>"}).to_dict()
FILES = {"portal_text.js", "portal_i18n.js", "portal_api.js", "portal_instruction_client.js", "portal_ui.js", "portal_ui_primitives.js"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Portal-Language, Content-Type")
        self.end_headers()

    def do_GET(self): self.respond()
    def do_POST(self): self.respond()
    def do_PUT(self): self.respond()

    def respond(self):
        parsed = urlsplit(self.path); query = parse_qs(parsed.query)
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        status, content_type, extra = 200, b"application/json", []
        if parsed.path == "/":
            content_type = b"text/html; charset=utf-8"
            language = query.get("lang", ["zh-CN"])[0]
            body = ('<!doctype html><meta charset="utf-8"><title>Portal error presentation</title>'
                    '<style>body{font:18px sans-serif;margin:28px}button{margin:6px;padding:10px}pre{white-space:pre-wrap}</style>'
                    '<h1>Portal error presentation</h1><div id="buttons"></div><pre id="result"></pre>'
                    f'<script>window.__PORTAL_LANGUAGE__={json.dumps(language)};window.PortalCompatibility={{identifier:n=>n}};'
                    f'window.__PORTAL_TRANSLATIONS__={json.dumps(CATALOG,ensure_ascii=False)};</script>'
                    + ''.join(f'<script src="/static/{f}"></script>' for f in ["portal_text.js", "portal_i18n.js", "portal_api.js", "portal_instruction_client.js", "portal_ui_primitives.js", "portal_ui.js"])).encode()
        elif parsed.path.startswith("/static/") and parsed.path.rsplit("/", 1)[-1] in FILES:
            content_type = b"text/javascript";body = (ROOT / "management_portal/static" / parsed.path.rsplit("/", 1)[-1]).read_bytes()
        elif parsed.path in ("/external", "/foreign"):
            status = 422; body = json.dumps({"error": "Access denied", **({"code": "vendor.denied"} if parsed.path == "/foreign" else {})}).encode()
            extra = [(b"access-control-allow-origin", b"*"), (b"access-control-expose-headers", b"Content-Language")]
            if parsed.path == "/foreign": extra.append((b"content-language", b"zh-CN"))
        else:
            mode = query.get("mode", ["flat"])[0]
            instruction = json.loads(raw or b"{}").get("instruction") if self.command == "POST" else None
            if instruction == "CreateUpload":
                body = json.dumps({"status": "committed", "result": {"upload_id": "upload_fixture", "upload_url": "/api/upload"}}).encode()
            elif instruction == "FixtureStream":
                content_type = b"text/event-stream";body = ('event: error\ndata: '+json.dumps(localization.localize_error(FIELDS, localization.request_locale(self.headers)))+'\n\n').encode()
            else:
                status = 200 if mode == "success" or instruction == "FixtureProtocol" else 422
                if instruction or mode == "nested" or parsed.path == "/api/upload":
                    payload = {"schema": "tfi.hatg-instruction-result.v2", "status": "failed", "instruction_id": "fixture-id", "error": FIELDS, "parameters": {"p0": "Access denied"}}
                else:
                    payload = normalize_json_error(status, {"error": "指令名无效：{p1}</script>" if mode == "cjk" else "Access denied", "details": FIELDS["details"], "parameters": {"p0": "Access denied"}})
                    if mode == "unknown": payload["code"] = "unknown.code"
                    if mode == "no-parameters": payload.update(code="instruction.in_progress", error="指令仍在执行", message="指令仍在执行")
                    if mode == "parameter": payload.update(code="instruction.owner_unavailable", details={"owner": "{p0}</script>", "message": "Access denied"})
                body = json.dumps(payload, ensure_ascii=False).encode()
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type), (b"content-length", str(len(body)).encode()), *extra]})
            await send({"type": "http.response.body", "body": body[:17], "more_body": True})
            await send({"type": "http.response.body", "body": body[17:]})
        events = []
        async def send(event): events.append(event)
        scope = {"type": "http", "path": parsed.path, "headers": [(k.lower().encode(), v.encode()) for k,v in self.headers.items()]}
        target = app if parsed.path in ("/external", "/foreign") else localization.PortalLocaleMiddleware(app)
        asyncio.run(target(scope, None, send))
        self.send_response(events[0]["status"])
        for key,value in events[0]["headers"]: self.send_header(key.decode(), value.decode())
        self.end_headers()
        self.wfile.write(b"".join(e.get("body", b"") for e in events))


if __name__ == "__main__":
    first = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    second = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    for server in [first, second]: Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"origin": f"http://127.0.0.1:{first.server_port}", "foreign": f"http://127.0.0.1:{second.server_port}"}), flush=True)
    try:
        import time
        while True: time.sleep(1)
    except KeyboardInterrupt: pass
    finally:
        first.shutdown();second.shutdown()
