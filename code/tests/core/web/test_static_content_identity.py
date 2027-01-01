"""Static-only deployment preserves the URL-to-bytes cache contract.

:module: platform.core
:design: decision_f25266e5a0e7
:importance: P1
"""
from tests.support.instance_test_support import selected_instance
from tests.support.runtime_configuration_support import configure_runtime, configured_runtime
import gzip
import hashlib
import os
from html import unescape
from urllib.parse import parse_qs, urlparse

from management_portal.web import http_static_files as static
from tests.support.portal_response_delivery_test_support import _ResponseHarness


def test_static_only_update_and_old_document_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(static, 'ROOT', tmp_path)
    configure_runtime(web_deployment='release')
    configure_runtime(build_id='development')
    (tmp_path / 'static').mkdir()
    asset = tmp_path / 'static/app.js'
    asset.write_bytes(b'const old = true;\n' * 200)
    html = b'<script src="/static/app.js?portal_v=development"></script>'
    old_html = static._version_static_asset_urls(html)
    old_url = unescape(old_html.decode().split('"')[1])

    def serve(url, etag=''):
        handler = _ResponseHarness()
        handler.path = url
        handler.headers['If-None-Match'] = etag
        static._serve_static_file(handler, asset, 'application/javascript')
        return handler

    first = serve(old_url)
    assert first.response_headers['Cache-Control'].endswith('immutable')
    old_stat = asset.stat()
    asset.write_bytes(b'const new = true;\n' * 200)
    # Same length/mtime must still invalidate the payload; ctime is part of its key.
    os.utime(asset, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    new_html = static._version_static_asset_urls(html)
    assert new_html != old_html
    new_url = unescape(new_html.decode().split('"')[1])
    assert parse_qs(urlparse(new_url).query)['portal_v'] == ['sha256-' + hashlib.sha256(asset.read_bytes()).hexdigest()]
    # Simulate a new Web worker with no process-local file payloads.
    static._STATIC_PAYLOAD_CACHE.clear()
    for tag in ('', first.response_headers['ETag'], '*'):
        stale = serve(old_url, tag)
        assert stale.status == 409
        assert stale.response_headers['Cache-Control'] == 'no-store'
        assert stale.wfile.getvalue() == b'Static asset version changed; reload the document'
    current = serve(new_url)
    assert current.status == 200
    assert gzip.decompress(current.wfile.getvalue()) == asset.read_bytes()
    assert current.response_headers['Cache-Control'].endswith('immutable')
    unchanged = serve(new_url, current.response_headers['ETag'])
    assert unchanged.status == 304
    assert unchanged.response_headers['Cache-Control'] == current.response_headers['Cache-Control']
    for url in ('/static/app.js', '/static/app.js?portal_v=development'):
        legacy = serve(url)
        assert legacy.status == 200
        assert legacy.response_headers['Cache-Control'] == 'public, max-age=0, must-revalidate'
    with selected_instance(tmp_path / 'paired', dev=True) as instance, configured_runtime(
        instance=instance, web_deployment='dev',
    ):
        assert serve(new_url).response_headers['Cache-Control'] == 'private, max-age=31536000, immutable'
        asset.write_bytes(b'const edited = true;')
        edited_url = unescape(static._version_static_asset_urls(html).decode().split('"')[1])
        assert edited_url != new_url
        assert serve(new_url, current.response_headers['ETag']).status == 409
        assert serve(edited_url).wfile.getvalue() == asset.read_bytes()


def test_versioning_cannot_read_outside_static_root(tmp_path, monkeypatch):
    monkeypatch.setattr(static, 'ROOT', tmp_path)
    (tmp_path / 'static').mkdir()
    (tmp_path / 'secret.js').write_text('not public')
    (tmp_path / 'static/link.js').symlink_to(tmp_path / 'secret.js')
    for url in ('/static/../secret.js', '/static/%2e%2e/secret.js', '/static/link.js'):
        html = f'<script src="{url}"></script>'.encode()
        assert static._version_static_asset_urls(html) == html


def test_native_static_versioning_matches_http_routes(tmp_path, monkeypatch):
    """Native static requests resolve the same bytes as versioned HTML."""
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread

    from management_portal.web import http_auth, serve_management_portal

    monkeypatch.setattr(static, 'ROOT', tmp_path)
    monkeypatch.setattr(
        http_auth, '_get_session_username',
        lambda request: 'alice' if request.headers.get('X-Test-Session') == 'yes' else None,
    )
    configure_runtime(web_deployment="release")
    files = {
        '/static/assets/logo.png': (b'logo', 'image/png'),
        '/static/vendor/package/entry.mjs': (b'export const value = 1;\n' * 200, 'text/javascript; charset=utf-8'),
        '/static/assets/private.txt': (b'not a public media file', 'text/plain'),
        '/static/internal.txt': (b'protected', 'text/plain'),
    }
    for url, (payload, _) in files.items():
        file = tmp_path / url.lstrip('/')
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(payload)

    from management_portal.web import frontend_publication
    from scripts.build_portal_module_graph import output
    manifest, payload = output(tmp_path, {})
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_bytes(payload)
    monkeypatch.setattr(frontend_publication, '_release', frontend_publication.Publications(tmp_path))
    with ThreadingHTTPServer(('127.0.0.1', 0), serve_management_portal.Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        try:
            def get(url, *, authenticated=False, method='GET'):
                headers = {'X-Test-Session': 'yes'} if authenticated else {}
                client.request(method, url, headers=headers)
                response = client.getresponse()
                return response.status, response.getheader('Content-Type'), response.read()

            for url in ('/static/assets/logo.png', '/static/vendor/package/entry.mjs', '/static/internal.txt'):
                payload, media_type = files[url]
                html = static._version_static_asset_urls(f'<link href="{url}">'.encode())
                versioned_url = unescape(html.decode().split('"')[1])
                assert versioned_url == f'{url}?portal_v=sha256-{hashlib.sha256(payload).hexdigest()}'
                protected = url == '/static/internal.txt'
                if protected:
                    assert get(versioned_url)[0] == 302
                assert get(versioned_url, authenticated=protected) == (200, media_type, payload)
                assert get(versioned_url, authenticated=protected, method='HEAD') == (200, media_type, b'')

                stale_url = url + '?portal_v=sha256-' + '0' * 64
                if protected:
                    assert get(stale_url)[0] == 302
                stale_headers = {'If-None-Match': '*'}
                if protected:
                    stale_headers['X-Test-Session'] = 'yes'
                client.request('GET', stale_url, headers=stale_headers)
                mismatch = client.getresponse()
                assert mismatch.status == 409 and mismatch.getheader('Cache-Control') == 'no-store'
                assert mismatch.read() == b'Static asset version changed; reload the document'
                if url.endswith('.mjs'):
                    for encoding in ('identity', 'gzip'):
                        headers = {'Accept-Encoding': encoding}
                        client.request('GET', versioned_url, headers=headers)
                        response = client.getresponse()
                        tag = response.getheader('ETag')
                        policy = response.getheader('Cache-Control')
                        assert response.status == 200 and 'immutable' in policy
                        assert response.getheader('Content-Encoding') == ('gzip' if encoding == 'gzip' else None)
                        data = response.read()
                        assert (gzip.decompress(data) if encoding == 'gzip' else data) == payload
                        suffix = '-gzip' if encoding == 'gzip' else ''
                        assert tag == '"sha256-' + hashlib.sha256(payload).hexdigest() + suffix + '"'
                        client.request('GET', versioned_url, headers={**headers, 'If-None-Match': 'W/' + tag})
                        cached = client.getresponse()
                        assert cached.status == 304 and cached.read() == b''
                        assert cached.getheader('ETag') == tag and cached.getheader('Cache-Control') == policy
                        assert cached.getheader('Vary') == 'Accept-Encoding'
                        print(encoding, cached.status, tag, policy)

            rejected = '/static/assets/private.txt'
            html = f'<link href="{rejected}">'.encode()
            assert static._version_static_asset_urls(html) == html
            assert get(rejected)[0] == 404
            assert get(rejected, authenticated=True)[0] == 404
        finally:
            client.close()
            server.shutdown()
            thread.join(timeout=2)


def test_browser_finishes_document_across_static_publication(tmp_path, monkeypatch, subtests):
    with selected_instance(tmp_path / 'paired', dev=True) as instance:
        for deployment in ('dev', 'release'):
            with subtests.test(deployment=deployment), configured_runtime(instance=instance, web_deployment=deployment):
                root = tmp_path / deployment
                root.mkdir()
                _check_browser_publication(root, monkeypatch)


def _check_browser_publication(tmp_path, monkeypatch):
    """HTML is issued, scripts change, then Chromium fetches its dependencies."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    import subprocess
    from threading import Thread
    from management_portal.web.page_bootstrap import inject_page_bootstrap

    monkeypatch.setattr(static, 'ROOT', tmp_path)
    assets = tmp_path / 'static'
    assets.mkdir()
    (assets / 'portal_theme.js').write_text('window.PortalI18n = {message: value => value};')
    (assets / 'application.mjs').write_text(
        'import {version} from "./dependency.js";\n'
        'const root = document.getElementById("workspace");'
        'root.textContent = "ready version " + version; PortalPageBoot.ready(root);')

    dependency = assets / 'dependency.js'
    def release(version):
        dependency.write_text(f'export const version = {version};')
        from scripts.build_portal_module_graph import output
        manifest, payload = output(tmp_path, {})
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_bytes(payload)

    release(1)
    documents = []
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def log_request(self, code='-', size='-'):
            responses.append((self.command, self.path, code))

        def do_GET(self):
            if urlparse(self.path).path == '/workspace':
                html = b'''<!doctype html><html><head><script src="/static/portal_theme.js"></script></head>
                <body><main id="workspace" data-portal-boot-required="Workspace"></main>
                <script type="module" src="/static/application.mjs"></script></body></html>'''
                html = inject_page_bootstrap(static._version_static_asset_urls(html))
                documents.append(self.path)
                if len(documents) == 1 or 'case=limit' in self.path:
                    release(len(documents) + 1)
                    static._STATIC_PAYLOAD_CACHE.clear()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif self.path.startswith('/static/'):
                file = assets / Path(urlparse(self.path).path).name
                static._serve_static_file(self, file, 'application/javascript')
            else:
                self.send_response(204)
                self.end_headers()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        script = Path(__file__).resolve().parents[1] / "javascript/static_publication.browser.cjs"
        result = subprocess.run(['node', str(script)], text=True, capture_output=True, timeout=45,
            input=json.dumps({'url': f'http://127.0.0.1:{server.server_port}/'}))
        assert result.returncode == 0, result.stdout + result.stderr
        assert documents == ['/workspace?case=ready'] * 3 + ['/workspace?case=limit'] * 3
        warm = [i for i, (_, path, _) in enumerate(responses) if path == '/workspace?case=ready'][-1]
        limit = next(i for i, (_, path, _) in enumerate(responses) if path == '/workspace?case=limit')
        rechecks = [path for _, path, _ in responses[warm + 1:limit] if path.startswith('/static/')]
        assert not rechecks, rechecks
        assert all(method == 'GET' for method, _, _ in responses)
        rejected = [url for _, url, status in responses if status == 409]
        assert len(rejected) == 4
        assert all(url.startswith('/static/dependency.js?portal_v=sha256-') for url in rejected)
        assert len(set(rejected)) == len(rejected)
        print(json.dumps({'documents': documents, 'responses': responses}), flush=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
