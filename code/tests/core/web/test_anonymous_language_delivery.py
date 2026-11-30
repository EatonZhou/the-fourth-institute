"""Anonymous language controls, delivery and document identity over the public Web routes.

:module: platform.core
:design: decision_27253e25f016
"""
import hashlib
import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from management_portal.features.test_framework.slots import acquire
from management_portal.web import http_static_files, serve_management_portal
from tests.support.instance_test_support import select_instance


@pytest.fixture
def anonymous_site(tmp_path, monkeypatch):
    name = '研究 "A" & <em>Lab</em>'
    select_instance(monkeypatch, tmp_path, site={'site_name': name})
    with ThreadingHTTPServer(('127.0.0.1', 0), serve_management_portal.Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', name
        finally:
            server.shutdown()
            thread.join()


def test_public_language_picker_requests_only_the_selected_catalog(anonymous_site, record_property):
    origin, name = anonymous_site
    manifest = json.loads((http_static_files.ROOT / 'static/portal_translation_manifest.json').read_bytes())
    public = manifest['catalogs']['public']
    lease = acquire('browser', 1, stop=lambda: False)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(locale='en-US')
                paths = []
                page.on('request', lambda request: paths.append(urlsplit(request.url).path))
                response = page.goto(origin + '/login')
                assert response.status == 200 and response.headers['cache-control'] == 'no-store'
                picker = page.locator('select[data-portal-language]')
                label = page.locator('label[for=usr]')
                expect(label).to_have_text('Username')
                expect(page.locator('[data-portal-site-name]')).to_have_text(name)
                assert page.locator('[data-portal-site-name] em').count() == 0
                assert page.title() == 'Login — ' + name
                page.locator('#usr').fill('draft')
                assert [p for p in paths if p.startswith('/static/translations/')] == [public['en']]
                for asset in ('portal_translation_manifest.js', 'portal_translation_loader.js'):
                    assert paths.count('/static/' + asset) == 1
                picker.select_option('zh-CN')
                expect(label).to_have_text('用户名')
                expect(page).to_have_title('登录 — ' + name)
                picker.select_option('en')
                expect(label).to_have_text('Username')
                expect(page.locator('#usr')).to_have_value('draft')
                assert [p for p in paths if p.startswith('/static/translations/')] == [public['en'], public['zh-CN']]
                assert '/static/portal_translations.js' not in paths
                record_property('login_catalogs', json.dumps([p for p in paths if p.startswith('/static/translations/')]))

                picker.select_option('original')
                expect(page.locator('html')).to_have_attribute('data-portal-language-preference', 'original')
                for route in ('/forgot-password', '/reset-password'):
                    paths.clear()
                    assert page.goto(origin + route).status == 200
                    for dependency in ('portal_password_recovery.mjs', 'portal_foundation.mjs', 'portal_api.js'):
                        assert paths.count('/static/' + dependency) == 1
                    assert page.evaluate('typeof window.PortalAPI.post') == 'function'
                    expect(picker).to_have_value('original')
                    assert not any(p.startswith('/static/translations/') for p in paths)
                    picker.select_option('en')
                    expect(page.locator('html')).to_have_attribute('lang', 'en')
                    assert [p for p in paths if p.startswith('/static/translations/')] == [public['en']]
                    assert '/static/portal_translations.js' not in paths
                    picker.select_option('original')
                    expect(page.locator('html')).to_have_attribute('data-portal-language-preference', 'original')
            finally:
                browser.close()
    finally:
        lease.release()


def test_anonymous_language_assets_revalidate_by_representation(anonymous_site, record_property):
    from http.client import HTTPConnection

    origin, _ = anonymous_site
    manifest = json.loads((http_static_files.ROOT / 'static/portal_translation_manifest.json').read_bytes())
    paths = ['/static/portal_translation_manifest.js', '/static/portal_translation_loader.js',
             *manifest['catalogs']['public'].values()]
    connection = HTTPConnection(urlsplit(origin).netloc, timeout=10)
    receipts = []
    try:
        for path in paths:
            connection.request('GET', path)
            response = connection.getresponse()
            data = response.read()
            version = 'sha256-' + hashlib.sha256(data).hexdigest()
            tag = response.getheader('ETag')
            assert response.status == 200 and tag == f'"{version}"'
            assert 'javascript' in response.getheader('Content-Type')
            revalidate = 'public, max-age=0, must-revalidate'
            immutable = 'public, max-age=31536000, immutable'
            assert response.getheader('Cache-Control') == revalidate
            versioned = path + '?portal_v=' + version
            connection.request('GET', versioned)
            pinned = connection.getresponse()
            assert pinned.status == 200 and pinned.read() == data
            assert pinned.getheader('ETag') == tag and pinned.getheader('Cache-Control') == immutable
            for url, cache in ((path, revalidate), (versioned, immutable)):
                connection.request('GET', url, headers={'If-None-Match': tag})
                cached = connection.getresponse()
                assert cached.status == 304 and cached.read() == b''
                assert cached.getheader('ETag') == tag and cached.getheader('Cache-Control') == cache
                receipts.append([url, cached.status, cache])
    finally:
        connection.close()
    record_property('revalidation', json.dumps(receipts))
