"""Selected engineering archives boot their shipped browser assets.

:module: operations.deployment
:profiles: local.fixture
:risk: no-external-side-effects
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from urllib.parse import urlsplit
import zipfile

import pytest

from management_common.code_environment import GENERATED_CODE_DIRECTORIES
from management_common.distribution.feature_manifest import installed_features
from management_portal.distribution.engineering import generate
from management_portal.features.test_framework.slots import acquire
from scripts.desktop_package import bundle_engineering
from scripts.tfi_release_install import validate_engineering


@pytest.fixture(scope='module')
def source_checkout(tmp_path_factory):
    code = Path(__file__).resolve().parents[3]
    target = tmp_path_factory.mktemp('frontend-source') / 'code'
    shutil.copytree(code, target, ignore=shutil.ignore_patterns(
        *GENERATED_CODE_DIRECTORIES, '.git', '*.pyc', '*.pyo'))
    subprocess.run(['git', 'init', '-q'], cwd=target, check=True)
    subprocess.run(['git', 'add', '.'], cwd=target, check=True)
    return target


@pytest.mark.parametrize('selection', ['minimal', 'full'])
def test_selected_archive_boots_login_and_generated_assets(source_checkout, tmp_path, selection, record_property):
    from playwright.sync_api import sync_playwright, expect

    available = {feature.key for feature in installed_features(source_checkout / 'management_portal/features')}
    features = sorted(available | {'portal_core', 'permission_system', 'model_request_timing', 'harness_recording'}) if selection == 'full' else ['portal_core', 'permission_system']
    engineering = tmp_path / 'engineering'
    manifest = generate(source_root=source_checkout, destination=engineering,
                        snapshot={'target_platforms': ['linux']}, resolved={'features': features},
                        database_sql='-- No user data in this asset fixture.\n')
    archive = tmp_path / 'engineering.zip'
    bundle_engineering(engineering, archive)
    unpacked = tmp_path / 'unpacked'
    with zipfile.ZipFile(archive) as zipped:
        assert zipped.testzip() is None
        assert set(zipped.namelist()) == {'manifest.json'} | {row['path'] for row in manifest['inventory']}
        zipped.extractall(unpacked)
    validate_engineering(unpacked / 'manifest.json')
    code = unpacked / 'code'
    selected = {feature.key for feature in installed_features(code / 'management_portal/features')}
    assert selected == (available if selection == 'full' else set())
    assert (code / 'tests').exists() == (selection == 'full')
    copies = json.loads((code / 'scripts/frontend_asset_copies.json').read_text())
    for item in copies:
        present = (code / item['output']).is_file()
        assert present == (selection == 'full' or '/zotero_prototype/' not in item['output'])
    # Paper's prototype directory is a runtime dependency, not disposable notes.
    assert (code / 'management_portal/features/paper/reader_app/zotero_prototype/index.html').exists() == (selection == 'full')

    # Both selections must ship the anonymous entry and the graph for its exact bytes.
    portal = code / 'management_portal'
    entry = portal / 'static/portal_join.mjs'
    digest = 'sha256-' + hashlib.sha256(entry.read_bytes()).hexdigest()
    graph = json.loads((portal / 'web/module_graph.json').read_bytes())['modules']
    assert './portal_user_enrollment.js' in graph[digest]['imports']
    assert '/static/portal_join.mjs' in json.loads((portal / 'web/public_static.json').read_bytes())['paths']

    # Exercise the unpacked package's HTML delivery and language selection.
    translation_index = json.loads((code / 'management_portal/static/portal_translation_manifest.json').read_bytes())
    assert set(translation_index['catalogs']) == {'core', 'public'} | {
        f for f in selected if (code / 'management_portal/features' / f / 'translations.json').is_file()
    }
    login_html = subprocess.check_output([sys.executable, '-B', '-c',
        "from pathlib import Path; import sys; "
        "from management_portal.web.http_static_files import _version_static_asset_urls; "
        "sys.stdout.buffer.write(_version_static_asset_urls(Path('management_portal/web/templates/login.html').read_bytes()))"
    ], cwd=code)
    responses = []
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/login':
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(login_html)
                return
            if path == '/fixture-readback':
                body = json.dumps({'selection': selection, 'ok': True}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(code / 'management_portal')))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    lease = acquire('browser', 1, stop=lambda: False)
    try:
        with sync_playwright() as playwright:
            options = {'headless': True, 'args': ['--no-sandbox']}
            if not Path(playwright.chromium.executable_path).is_file():
                candidates = sorted((Path.home() / '.cache/ms-playwright').glob('chromium-*/chrome-linux64/chrome'))
                assert candidates, 'Chromium is required for the package browser fixture'
                options['executable_path'] = str(candidates[-1])
            browser = playwright.chromium.launch(**options)
            try:
                page = browser.new_page(service_workers='block', locale='en-US')
                errors, external = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.on('response', lambda response: responses.append({'path': urlsplit(response.url).path, 'status': response.status}))
                def local_only(route):
                    if route.request.url.startswith(origin + '/'):
                        route.continue_()
                    else:
                        external.append(route.request.url)
                        route.abort()
                page.route('**/*', local_only)
                assert page.goto(origin + '/login?username=fixture', wait_until='networkidle').status == 200
                expect(page.locator('#usr')).to_have_value('fixture')
                expect(page.locator('#pwd')).to_be_focused()
                expect(page.locator('#pwd').locator('..')).to_contain_text('Password')
                assert [row['path'] for row in responses if row['path'].startswith('/static/translations/')] == [
                    translation_index['catalogs']['public']['en']]
                readback = page.evaluate("() => window.PortalAPI.get('/fixture-readback')")
                assert readback == {'selection': selection, 'ok': True}
                d3 = next(item['output'] for item in copies if '/vendor/d3/' in item['output'])
                page.add_script_tag(url=origin + '/' + d3.removeprefix('management_portal/'))
                assert page.evaluate('() => d3.sum([1, 2, 3])') == 6
                page.add_script_tag(url=origin + '/static/portal_resident_service.js')
                assert page.evaluate('() => typeof PortalResidentService.createClient') == 'function'
                record_property('browser_readback', json.dumps(readback))
                record_property('http_responses', json.dumps(responses))
                assert errors == []
                assert external == []
                # This file server intentionally has no authentication service.
                # Chromium may probe conditional Passkey availability; every
                # shipped asset and the readback endpoint must still load.
                assert not [row for row in responses if row['status'] != (
                    501 if row['path'] == '/api/auth/passkeys/options' else 200)]
            finally:
                browser.close()
    finally:
        lease.release()
        server.shutdown()
        server.server_close()
        thread.join()
    record_property('features', json.dumps(features))
    record_property('archive', str(archive))
    record_property('inventory_entries', str(len(manifest['inventory'])))
