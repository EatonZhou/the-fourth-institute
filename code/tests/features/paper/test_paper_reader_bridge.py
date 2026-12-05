"""
:module: workflow.paper
"""
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from management_portal.features.paper import reader_annotations as module
from tests.support.paper_reader_annotations_test_support import batch, reader_tool_client, selector
from tests.support.security_http_support import session_headers


def test_transport_real_pg_bridge(reader_tool_client, monkeypatch):
    from management_portal.features.paper import reader_service
    def authenticate(context):
        assert context == "alice"
        return context
    def resolve(context, value):
        assert context == "alice" and value == selector()
        return module.Attachment(**selector())
    store = module.AnnotationStore(authenticate=authenticate, resolve_attachment=resolve)
    monkeypatch.setattr(reader_service, "production_service", lambda: store)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            length = int(self.headers['Content-Length'])
            assert length <= module.MAX_BYTES and self.path == '/api/tools/execute'
            response = reader_tool_client.post(self.path, content=self.rfile.read(length),
                                               headers={**session_headers(), "Content-Type": "application/json"})
            self.send_response(response.status_code)
            self.end_headers()
            self.wfile.write(response.content)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        script = (Path(__file__).parents[3] / 'tests/core/javascript/zotero_reader_pg_bridge.mjs')
        result = subprocess.run(['node', str(script), f'http://127.0.0.1:{server.server_port}'], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        assert 'PASS real PG bridge' in result.stdout
    finally:
        server.shutdown(); server.server_close(); thread.join(5)


def test_geometry_and_read_limit(monkeypatch):
    store = module.AnnotationStore(authenticate=lambda c: 'geometry-test', resolve_attachment=lambda c, v: module.Attachment(**v))
    good = batch()
    good['upserts'][0]['position']['rects'] = [[-5, -4, 20, 30]]
    store.commit(None, good)  # Crop-relative negative coordinates are valid.
    for position in [dict(pageIndex=0, rects=[[4, 3, 2, 5]]),
                     dict(pageIndex=0, rects=[[0, 1, True, 4]]),
                     dict(pageIndex=0, rects=[]),
                     dict(pageIndex=0, rects=[[0, 0, 1, 1]], nextPageRects=[[0, 0, 1, 1]]),
                     dict(pageIndex=0, rects=[[0, 0, 1, 1]], rotation=45),
                     dict(pageIndex=0, rects=[[0, 0, 1, 1]], unsupported=1)]:
        bad = batch('bad', '1'); bad['upserts'][0]['position'] = position
        with pytest.raises(ValueError): store.commit(None, bad)
    monkeypatch.setattr(module, 'MAX_READ_ROWS', 0)
    with pytest.raises(ValueError, match='read limit'): store.read(None, selector())
    monkeypatch.setattr(module, 'MAX_READ_ROWS', 4096)
    monkeypatch.setattr(module, 'MAX_READ_BYTES', 1)
    with pytest.raises(ValueError, match='read limit'): store.read(None, selector())
