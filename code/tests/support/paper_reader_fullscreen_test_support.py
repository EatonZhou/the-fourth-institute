"""Shared test fixtures for paper reader fullscreen."""
from management_portal.features.paper import metadata
from tests.support.directory_task_support import run_directory_tasks

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import pytest
from tests.support.paper_reader_hooks_test_support import reader_cleanup, setup_paper
from tests.support.session_router_trust_boundary_test_support import _configure_portal_session
from management_portal.features.paper import http as http_paper; from management_portal.web import web_accounts, http_auth
from management_portal.permission_system.access.portal_access_control import PortalAccessStore


def run_host(tmp_path, monkeypatch, browser, script, *, translation=False):
    paper, bundle, store = setup_paper(tmp_path, monkeypatch)
    access = PortalAccessStore()
    from management_portal.web import personal_ama
    monkeypatch.setattr(personal_ama, 'provision_account', lambda *a, **k: None)
    for user in ('reader_one', 'reader_two'): access.upsert_user(user, actor='CASE')
    _configure_portal_session(tmp_path, monkeypatch, access)
    tokens = [web_accounts._issue_session_token(u) for u in ('reader_one', 'reader_two')]
    google_calls = []
    if translation:
        import io
        from management_portal.features.paper import translation_service as paper_translation_service
        from management_portal.features.paper.translation_google import GoogleTransport
        monkeypatch.setattr(paper_translation_service, '_production', None)
        owner = paper_translation_service.production_service()
        # The initial selection uses automatic mode. Supply deterministic cache
        # material without requiring this isolated fixture to have model accounts.
        from tests.support.paper_translation_service_test_support import configure
        configure(owner, 'deepseek', configuration=lambda context: {'revision': 'synthetic-reader'})
        configure(owner, 'kimi', configuration=lambda _: None)
        class Response(io.BytesIO):
            status = 200
        def opener(request, **kwargs):
            google_calls.append(request.full_url)
            return Response(json.dumps([[['正式隔离译文', 'synthetic']]]).encode())
        configure(owner, 'google', transport=GoogleTransport(opener=opener))
        # Real route/owner/cache/transport; only the external Google HTTP I/O is synthetic.
        monkeypatch.setattr(owner.execution, 'submit', lambda *a, **k: pytest.fail('unexpected model request'))
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.hatg import routing
    from management_portal.web import asgi, web_isa

    kernel = web_isa.build_kernel()
    resolve_kernel = routing.kernel_for
    monkeypatch.setattr(routing, 'kernel_for', lambda owner, **options:
                        kernel if owner == 'web' else resolve_kernel(owner, **options))
    app = Starlette(routes=[Route('/api/tools/execute', asgi.tools_api, methods=['POST'])])
    definitions = http_paper.routes(object())
    from management_portal.features.paper import recent as paper_recent
    monkeypatch.setattr(paper_recent, 'get_resource_service', lambda: type('R', (), {'get': lambda *a, **k: {'resource_id': paper}})())
    monkeypatch.setattr(paper_recent, 'resource_index_papers_by_ids', lambda ids, **k: [{'id': i, 'title': i} for i in ids])
    root = Path(__file__).resolve().parents[2]
    from management_portal.resources.portal import portal_route_script
    routes_file = tmp_path / 'reader-routes.js'
    routes_file.write_bytes(portal_route_script())
    bootstrap = r'''<meta charset="utf-8"><link rel="stylesheet" href="/static/paper.css"><script>
window.PortalI18n={t:(s,p={})=>s.replace(/\{(\w+)\}/g,(_,k)=>p[k]??'{'+k+'}'),message:s=>s,requestLanguage:()=> 'zh-CN',html:(s,...v)=>s.reduce((a,x,i)=>a+x+(v[i]??''),'')};
window.PortalI18n.text=window.PortalI18n.html;
window.readerChat={width:()=>320,mount:()=>()=>{},addSelection:()=>{},answers:()=>[]};
</script><script src="/static/portal_ui_primitives.js"></script><script src="/static/portal_workbench.js"></script><script src="/static/paper_artifact_presentation.js"></script>'''
    workbench_scripts = ['/static/portal_api.js', '/static/portal_instruction_client.js', '/static/portal_workbench.mjs']
    bootstrap = bootstrap.replace('<script src="/static/portal_workbench.js"></script>',
                                  '<script src="/static/portal_api.js"></script>'
                                  '<script src="/static/portal_instruction_client.js"></script>'
                                  '<script type="module" src="/static/portal_workbench.mjs"></script>')
    (bundle / 'paper.pdf').write_bytes((root/'tests/fixtures/paper-synthetic-means.pdf').read_bytes())
    from management_portal.resources.directory.registrations import register_owned
    second = tmp_path / 'second'; second.mkdir()
    (second / 'paper.pdf').write_bytes((bundle / 'paper.pdf').read_bytes())
    metadata.save_manifest(tmp_path, second, {'paper_id':'paper_abcdef012345','title':'Second','files':{'pdf':'paper.pdf'}}, create=True)
    register_owned('paper', 'paper_abcdef012345', [second])
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self): self.dispatch()
        def do_GET(self): self.dispatch()
        def dispatch(self):
            parsed = urlsplit(self.path)
            if parsed.path == '/api/tools/execute' and self.command == 'POST':
                response = gateway.post(parsed.path, headers=dict(self.headers),
                                        content=self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(response.status_code)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(response.content)
                return
            if parsed.path == '/integration':
                self.send_response(200); self.send_header('Content-Type','text/html'); self.end_headers()
                self.wfile.write(bootstrap.encode() + (root/'tests/fixtures/paper-reader-recent.html').read_bytes()); return
            if parsed.path == '/static/paper.css':
                self.send_response(200); self.send_header('Content-Type','text/css'); self.end_headers()
                self.wfile.write((root/'management_portal/features/paper/static/paper.css').read_bytes()); return
            if parsed.path == '/':
                self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers()
                self.wfile.write((bootstrap + '''<script type="module">import {openReader} from '/static/paper_fullscreen_reader.js';
window.signals=[];window.openDocument=(embedded=false)=>{window.host=openReader({chat:window.readerChat,container:embedded?()=>document.getElementById('readerSlot'):undefined,paper:''' + json.dumps({'id': paper, 'title': 'Synthetic', 'pdf_url': '/original.pdf'}) + ''',principal:'reader_one',onReady:s=>signals.push({paperId:s.paperId,fingerprint:s.fingerprint}),onClose:()=>window.readerClosed=true});};window.ready=true;</script><div id="readerSlot" style="width:700px;height:600px"></div>''').encode()); return
            if (parsed.path.startswith('/static/') and parsed.path.endswith('.mjs')
                and (root / 'management_portal/static' / Path(parsed.path).name).is_file()) or parsed.path in workbench_scripts or parsed.path in ('/static/paper_fullscreen_reader.js', '/static/paper_reader.js', '/static/paper_personal.js', '/static/paper_detail.js', '/static/portal_ui_primitives.js', '/static/portal_workbench.js', '/static/paper_library_view.js', '/static/paper_artifact_presentation.js'):
                self.send_response(200); self.send_header('Content-Type','text/javascript'); self.end_headers()
                name = Path(parsed.path).name
                static = root / 'management_portal' / ('features/paper/static' if name.startswith('paper_') else 'static')
                self.wfile.write((static / name).read_bytes()); return
            for d in definitions:
                if d.matches(self.command, parsed.path, 'dual-auth') or d.matches(self.command, parsed.path, 'protected'):
                    if d.phase == 'protected' and not http_auth._check_session(self): self.send_error(401); return
                    return d.handler(self, parsed, '')
            self.send_error(404)
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    gateway = TestClient(app, base_url=f'http://127.0.0.1:{server.server_port}')
    thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        script_path = root / 'tests/features/paper/javascript' / script
        if not script_path.is_file():
            script_path = root / 'tests/core/javascript' / script
        result = subprocess.run(['node',str(script_path),
            f'http://127.0.0.1:{server.server_port}',browser,http_auth._SESSION_COOKIE,*tokens],capture_output=True,text=True,timeout=90,env={**os.environ, 'TMPDIR': str(tmp_path), 'READER_ROUTES': str(routes_file)})
        assert result.returncode == 0, result.stdout + result.stderr
        if translation: assert len(google_calls) == 1, 'second operation must use the private cache'
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        queue = get_directory_cleanup_store()
        before = {r['cleanup_id'] for r in queue.status()}
        store.delete_paper(paper, actor='reader_one')
        route, objects, cause = reader_cleanup(paper)
        route.handler(objects, cause)
        ids = {r['cleanup_id'] for r in queue.status()} - before
        assert ids
        for cleanup_id in ids: run_directory_tasks(queue, cleanup_id=cleanup_id)
        assert not bundle.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        gateway.close()
