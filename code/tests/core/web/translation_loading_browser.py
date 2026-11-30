"""Direct Chromium contract check; serves private product bytes, no business backend."""
import json
import mimetypes
from pathlib import Path
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from management_portal.web import http_static_files, script_groups
from management_portal.resources.portal import portal_route_script
from playwright.sync_api import sync_playwright


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/login':
                data = (ROOT/'management_portal/web/templates/login.html').read_bytes()
                mode = parse_qs(urlparse(self.path).query).get('language', [None])[0]
                if mode in ('original', 'zh-CN', 'en'):
                    data = data.replace(b'<head>', ('<head><script>window.__PORTAL_LANGUAGE__='+json.dumps(mode)+';</script>').encode(), 1)
                data = http_static_files._version_static_asset_urls(data)
                mime = 'text/html; charset=utf-8'
            elif path == '/chat':
                scripts = ['/static/portal_state.js', '/static/portal_text.js', '/static/portal_i18n.js',
                    '/static/portal_ui_primitives.js', '/static/portal_overlay.js', '/static/portal_ui.js',
                    '/static/portal_resource_chips.js', '/static/portal_image_editor.js',
                    '/static/portal_editor_open_service.js', '/static/portal_command_registry.js',
                    '/static/portal_workbench_context.js', '/static/resident_protocol.js',
                    *script_groups.scripts('portal-workbench'), *script_groups.scripts('chat-workspace')]
                data = ('<!doctype html><html><head><meta charset="utf-8"><script>'+portal_route_script().decode()+'</script>'+''.join(
                    f'<script src="{s}"></script>' for s in dict.fromkeys(scripts))+
                    '</head><body><main id="chat"></main></body></html>').encode()
                data = http_static_files._version_static_asset_urls(data)
                mime = 'text/html; charset=utf-8'
            elif path.startswith('/static/'):
                file = http_static_files._static_fallback_file(path)
                if file is None:
                    self.send_error(404); return
                data = file.read_bytes()
                mime = 'text/javascript' if file.suffix in ('.js', '.mjs') else (mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
            else:
                self.send_error(404); return
            requests.append({'path':path,'url':self.path,'bytes':len(data)})
            self.send_response(200); self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    results = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for mode in (() if '--chat-only' in sys.argv else ('original', 'zh-CN', 'en')):
                    context = browser.new_context(viewport={'width':1000,'height':760})
                    context.add_init_script('window.__PORTAL_LANGUAGE__='+json.dumps(mode))
                    page = context.new_page()
                    start = len(requests)
                    page.goto(base+'/login', wait_until='networkidle')
                    page.wait_for_function('window.PortalText?.hasTranslator()')
                    value = page.evaluate('PortalI18n.t("Login")')
                    assert value == ('登录' if mode == 'zh-CN' else 'Login'), (mode, value)
                    catalogs = [r for r in requests[start:] if '/translations/' in r['path']]
                    assert bool(catalogs) == (mode != 'original'), catalogs
                    assert all('/public.' in r['path'] for r in catalogs)
                    page.screenshot(path=str(output/f'login-{mode}.png'))
                    if mode == 'original':
                        # The real public picker must wait for its target catalog.
                        await_result = page.evaluate('PortalI18n.set("en", {reload:false}).then(()=>PortalI18n.t("用户名"))')
                        assert await_result == 'Username', await_result
                        page.route('**/translations/*zh-CN*', lambda route: route.abort())
                        failed = page.evaluate('PortalI18n.set("zh-CN", {reload:false}).then(()=>false,()=>true)')
                        assert failed and page.evaluate('PortalI18n.requestLanguage()') == 'en'
                        page.unroute('**/translations/*zh-CN*')
                        page.evaluate('PortalI18n.set("zh-CN", {reload:false})')
                        assert page.evaluate('PortalI18n.t("Login")') == '登录'
                        page.evaluate('Promise.all([PortalI18n.set("en",{reload:false}), PortalI18n.set("original",{reload:false})])')
                        assert page.evaluate('PortalI18n.requestLanguage()') == 'original'
                    results.append({'page':'login','mode':mode,'catalogs':catalogs,'text':value})
                    context.close()
                if '--chat-only' not in sys.argv:
                    for mode in ('original', 'zh-CN'):
                        context = browser.new_context(locale='en-US')
                        context.add_init_script('localStorage.setItem("tfi.portal.language","en")')
                        page = context.new_page(); start = len(requests)
                        page.goto(base+'/login?language='+mode, wait_until='networkidle')
                        catalogs = [r for r in requests[start:] if '/translations/' in r['path']]
                        assert (not catalogs) if mode == 'original' else all('.zh-CN.' in r['path'] for r in catalogs)
                        assert page.evaluate('PortalI18n.requestLanguage()') == mode
                        results.append({'page':'server-language-precedence','mode':mode,'catalogs':catalogs})
                        context.close()
                    context = browser.new_context()
                    context.add_init_script('window.__PORTAL_LANGUAGE__="en"')
                    page = context.new_page()
                    page.route('**/translations/*', lambda route: route.abort())
                    page.goto(base+'/login', wait_until='networkidle')
                    page.locator('#usr').fill('kept-user-input')
                    assert page.evaluate('PortalI18n.t("用户名")') == '用户名'
                    page.unroute('**/translations/*')
                    page.evaluate('PortalI18n.set("en", {reload:false})')
                    assert page.evaluate('PortalI18n.t("用户名")') == 'Username'
                    assert page.locator('#usr').input_value() == 'kept-user-input'
                    results.append({'page':'login-failure-retry','original_fallback':True,'input_preserved':True})
                    context.close()
                    for missing in ('portal_translation_manifest.js', 'portal_translation_loader.js'):
                        context = browser.new_context()
                        context.add_init_script('window.__PORTAL_LANGUAGE__="en"')
                        page = context.new_page()
                        page.route('**/'+missing+'*', lambda route: route.abort())
                        page.goto(base+'/login', wait_until='networkidle')
                        assert page.evaluate('PortalI18n.t("用户名")') == '用户名'
                        assert page.evaluate('PortalI18n.set("zh-CN",{reload:false}).then(()=>false,()=>true)')
                        assert page.evaluate('PortalI18n.requestLanguage()') == 'en'
                        results.append({'page':'bootstrap-failure','missing':missing,'source_fallback':True})
                        context.close()
                context = browser.new_context()
                context.add_init_script('window.__PORTAL_LANGUAGE__="en"')
                page = context.new_page(); start = len(requests)
                errors=[]; page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(base+'/chat', wait_until='networkidle')
                print('Chat page errors:', errors, flush=True)
                page.wait_for_function('!!window.PortalChatWorkspace', timeout=10000)
                page.evaluate('window.fixtureWorkspace = PortalChatWorkspace.createWorkspace({root:document.querySelector("#chat"), id:"translation-check", title:"Chat", onRefresh(){}})')
                assert page.get_by_role('button', name='Refresh Chat Workspace', exact=True).count() == 1
                assert page.evaluate('PortalI18n.t("刷新 Chat Workspace")') == 'Refresh Chat Workspace'
                catalogs=[r for r in requests[start:] if '/translations/' in r['path']]
                assert all('/core.en.' in r['path'] for r in catalogs), catalogs
                assert page.evaluate('typeof PortalI18n.text`用户 ${"<b>{p0}</b>"}`') == 'string'
                before = len(requests)
                page.evaluate('''async () => {
                    const asset = Object.keys(__PORTAL_TRANSLATION_MANIFEST__.assets).find(k => __PORTAL_TRANSLATION_MANIFEST__.assets[k] === 'notice_board');
                    await PortalTranslationLoader.ensureSources([asset]);
                    await PortalTranslationLoader.ensureSources([asset]);
                }''')
                feature_requests=[r for r in requests[before:] if '/translations/' in r['path']]
                assert len(feature_requests) == 1 and '/notice_board.en.' in feature_requests[0]['path']
                assert not errors, errors
                page.screenshot(path=str(output/'chat-en.png'))
                page.evaluate('fixtureWorkspace.destroy()')
                results.append({'page':'chat','mode':'en','catalogs':catalogs,'errors':errors})
                results.append({'page':'feature-demand','catalogs':feature_requests,'repeat_fetches':0})
                context.close()
            finally: browser.close()
    finally: server.shutdown(); server.server_close()
    (output/'browser.json').write_text(json.dumps({'results':results,'requests':requests},ensure_ascii=False,indent=2))
    print(json.dumps(results,ensure_ascii=False))


if __name__ == '__main__': run(Path(sys.argv[1]))
