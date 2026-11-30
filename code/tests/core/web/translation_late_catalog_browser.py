"""Real browser: a feature dictionary arriving after source-text HTML was cached."""
import json
import sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from management_portal.web import http_static_files


def run(destination):
    destination.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((ROOT/'management_portal/static/portal_translation_manifest.json').read_text())
    core = json.loads((ROOT/'management_portal/static/portal_translations.json').read_text())
    feature = json.loads((ROOT/'management_portal/features/notice_board/translations.json').read_text())
    key = next(k for k,v in feature.items() if k not in core and v['en'] != k and '<' not in k and '{' not in k)
    expected = feature[key]['en']
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            path = self.path.split('?',1)[0]
            if path == '/':
                scripts = ['portal_translation_manifest.js','portal_translation_loader.js','portal_state.js','portal_text.js','portal_i18n.js']
                body = ('<!doctype html><html><head><meta charset="utf-8"><script>window.__PORTAL_LANGUAGE__="en";</script>'+
                        ''.join('<script src="/static/'+s+'"></script>' for s in scripts)+
                        '</head><body><main id="result"></main></body></html>').encode()
                mime = 'text/html; charset=utf-8'
            elif path.startswith('/static/'):
                file = http_static_files._static_fallback_file(path)
                if file is None: self.send_error(404); return
                body = file.read_bytes(); mime = 'text/javascript'
            else: self.send_error(404); return
            requests.append({'path':path,'bytes':len(body)})
            self.send_response(200); self.send_header('Content-Type',mime); self.end_headers(); self.wfile.write(body)
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    Thread(target=server.serve_forever,daemon=True).start()
    result = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.goto(f'http://127.0.0.1:{server.server_port}/')
                page.evaluate("""key => {
                    window.parts = Object.freeze(['<button>'+key+'</button>']);
                    window.draw = () => document.querySelector('#result').innerHTML = PortalI18n.html(parts);
                    window.sourceMarkup = '<p>'+key+'</p>';
                    draw(); PortalI18n.markup(sourceMarkup);
                }""",key)
                assert page.locator('button').inner_text() == key
                asset = next(k for k,v in manifest['assets'].items() if v == 'notice_board')
                page.route('**/translations/*',lambda route: route.abort())
                page.evaluate('asset => PortalTranslationLoader.ensureSources([asset])',asset)
                page.evaluate('draw()')
                assert page.locator('button').inner_text() == key
                page.unroute('**/translations/*')
                page.evaluate('asset => PortalTranslationLoader.ensureSources([asset])',asset)
                page.evaluate('draw()')
                result = {'source':key,'expected':expected,'actual':page.locator('button').inner_text(),
                          'text':page.evaluate('key => PortalI18n.t(key)',key),
                          'markup':page.evaluate('PortalI18n.markup(sourceMarkup)')}
                (destination/'late-catalog.json').write_text(json.dumps({'result':result,'requests':requests},ensure_ascii=False,indent=2))
                assert result['actual'] == expected, result
                assert result['markup'] == '<p>'+expected+'</p>',result
                page.screenshot(path=str(destination/'late-catalog.png'))
                before = len(requests)
                page.evaluate('asset => PortalTranslationLoader.ensureSources([asset])',asset)
                assert len(requests) == before
                page.evaluate('PortalI18n.set("original",{reload:false})')
                page.evaluate('draw()')
                assert page.locator('button').inner_text() == key
                print(json.dumps({'passed':True,**result,'repeat_requests':0},ensure_ascii=False))
            finally: browser.close()
    finally: server.shutdown();server.server_close()

if __name__ == '__main__': run(Path(sys.argv[1]))
