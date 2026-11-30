"""Real sockets and Chromium at both Web entries; domain calls stay in fixtures.

:module: platform.core
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from functools import partial
from http.server import ThreadingHTTPServer

from starlette.applications import Starlette
from starlette.routing import Route
import uvicorn

from management_portal.web import asgi, http_auth, http_responses
from management_portal.web.http_routes import RouteDefinition, RouteDispatcher
from management_portal.identity.portal_session_auth import session_cookie_name


def test_browser_dual_entry_identity_origin_and_progressive_body(monkeypatch, tmp_path):
    release = threading.Event()
    sessions = {'fixture': 'reader'}
    effects = []
    def check(request, parsed, actor):
        effects.append((request.command, actor))
        http_responses._serve_json(request, 200, {'actor': actor, 'padding': 'x' * 4096})
    def page(request, parsed, actor):
        http_responses._serve_payload(request, 200, b'<!doctype html><title>G3 HTTP transport</title><main>HTTP transport probe</main>', 'text/html')
    def stream(request, parsed, actor):
        request.send_response(200); request.send_header('Content-Type', 'text/plain'); request.end_headers()
        request.wfile.write(b'first\n'); request.wfile.flush()
        if release.wait(10): request.wfile.write(b'last\n')
    routes = [RouteDefinition('GET','/g3',page,'fixture',phase='public'),
              RouteDefinition('GET','/api/g3/stream',stream,'fixture')]
    routes += [http_auth._principal_route(method,'/api/g3/check',check,'fixture') for method in ['GET','POST']]
    monkeypatch.setattr(asgi.portal, '_PORTAL_HTTP_ROUTES', RouteDispatcher(routes))
    monkeypatch.setattr(http_auth.page_api_auth, 'authorize', lambda auth: auth['id'])
    monkeypatch.setattr(http_auth.agent_token_auth, 'authenticate_bearer_token', lambda token, **kw: {'agent_id':'resident_aaaaaaaaaaaa'} if token=='fixture-resident' else None)
    from management_portal.execution.shared import tool_settings
    monkeypatch.setattr(tool_settings,'view',lambda context,resident_id: {'actor':context.caller,'entry':context.entry})
    monkeypatch.setattr(tool_settings,'save',lambda context,payload: {'actor':context.caller,'entry':context.entry})
    class Quiet(asgi.portal.Handler):
        def log_message(self, *args): pass
    sync = ThreadingHTTPServer(('127.0.0.1',0), partial(Quiet,resolve_session=sessions.get))
    sync_thread=threading.Thread(target=sync.serve_forever,daemon=True);sync_thread.start()
    async def release_stream(request):
        from starlette.responses import JSONResponse
        release.set(); return JSONResponse({'released':True})
    app=Starlette(routes=[Route('/api/tool-settings',asgi.tool_settings_api,methods=['GET','POST']),Route('/release',release_stream),Route('/{path:path}',asgi.portal_http,methods=['GET','HEAD','POST','OPTIONS'])])
    app.state.resolve_browser_session=sessions.get
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,lifespan='off',access_log=False,log_level='error'))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True);thread.start()
    try:
        for _ in range(300):
            if server.started: break
            time.sleep(.01)
        assert server.started
        evidence=Path(os.environ.get('G3_EVIDENCE_DIR',tmp_path))
        argv=['node',str(Path(__file__).resolve().parents[1]/'javascript/g3_http.browser.cjs')]
        value={'sync':f'http://127.0.0.1:{sync.server_address[1]}','asgi':f'http://127.0.0.1:{port}','cookie':session_cookie_name(),'evidence':str(evidence)}
        result=subprocess.run(argv,input=json.dumps(value),text=True,capture_output=True,timeout=40)
        evidence.mkdir(parents=True,exist_ok=True)
        (evidence/'browser-command.json').write_text(json.dumps({'argv':argv,'exit':result.returncode,'cwd':os.getcwd(),'transport':'real loopback HTTP/Chromium; fixture identities and domains'},indent=2))
        (evidence/'browser.stdout').write_text(result.stdout)
        (evidence/'browser.stderr').write_text(result.stderr)
        assert result.returncode==0,result.stdout+result.stderr
        assert sum(1 for method,actor in effects if method=='POST' and actor=='reader')==2
        assert ('POST','resident_aaaaaaaaaaaa') in effects
    finally:
        release.set();server.should_exit=True;thread.join(5);sock.close()
        sync.shutdown();sync.server_close();sync_thread.join(3)
