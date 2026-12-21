"""New-instance HTTP acceptance, with real owners and an isolated Web process.

Run as a module with ROOT and include/exclude. Only host path selection and
runtime topology are configured; authentication, HTTP routes and owners are real.
"""
from collections import Counter
from contextlib import contextmanager, redirect_stdout
import io
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        path = attrs.get('src') if tag == 'script' else (
            attrs.get('href') if tag == 'link' and attrs.get('rel') == 'stylesheet' else None)
        if path and path.startswith('/'):
            self.paths.add(path)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpClient:
    def __init__(self, origin):
        self.origin = origin
        self.cookies = CookieJar()
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(self.cookies), NoRedirect())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def request(self, method, path, **kwargs):
        headers = {}
        payload = None
        if 'json' in kwargs:
            payload = json.dumps(kwargs['json']).encode()
            headers['Content-Type'] = 'application/json'
        elif 'data' in kwargs:
            payload = urlencode(kwargs['data']).encode()
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        req = Request(self.origin + path, data=payload, headers=headers, method=method)
        try:
            response = self.opener.open(req, timeout=40)
        except HTTPError as error:
            response = error
        with response:
            body = response.read().decode('utf-8')
            return SimpleNamespace(status_code=response.status, headers=response.headers,
                                   text=body, json=lambda: json.loads(body))

    def get(self, path):
        return self.request('GET', path)


def configure(root, dsn):
    from management_common import host_instances
    host_instances.user_home = lambda: root / 'host-home'
    os.environ['PORTAL_INSTANCE_ROOT'] = str(root / 'instance')
    os.environ['PORTAL_DATABASE_URL'] = dsn
    from management_common.runtime_configuration import RuntimeConfiguration, bind_configuration
    bind_configuration(RuntimeConfiguration(database_url=dsn, database_namespace='',
        component='web', web_deployment='release', local_services=frozenset({'society', 'resource'}),
        isa_routing='local', notifications_enabled=False, watch_filesystem=False,
        socket_paths=(('web', root / 'web.sock'), ('execution', root / 'execution.sock'))))


@contextmanager
def execution_owner(root):
    from management_portal.execution.accounts.accounts import ExecutionAccounts
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.service import ExecutionServiceServer

    scheduler = Scheduler(accounts=ExecutionAccounts(()))
    with ExecutionServiceServer(root / 'execution.sock', scheduler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert server.started.wait(10), 'isolated ExecutionService did not start'
            yield
        finally:
            server.shutdown()
            thread.join()


def serve(root, port):
    configure(root, os.environ['PORTAL_DATABASE_URL'])
    # In this compact topology the ResourceService owner is in process. Run
    # its production warmup/permission lifecycle before accepting HTTP, just
    # as resources.server does; Store.ensure alone only installs empty tables.
    from management_portal.resources import get_resource_service
    resource = get_resource_service()
    resource.warm()
    resource.ensure_permission_instance()
    resource.merge_permission_sources()
    resource.complete_permission_instance()
    # Use the production server/app, without its asset-build CLI side effect.
    import uvicorn
    from management_portal.web.web_server import APP, PortalWebServer
    try:
        with execution_owner(root):
            (root / 'owners-ready').touch()
            PortalWebServer(uvicorn.Config(APP, host='127.0.0.1', port=port,
                access_log=False, timeout_graceful_shutdown=5)).run()
    finally:
        resource._index().adapter_layer.stop(timeout=10)
        from management_common.postgres.database import close_all_database_pools
        close_all_database_pools()


def exercise_example(workspace):
    """Run the shipped offline example, and distinguish evolution from a frame dump."""
    script = workspace / 'lenia_demo.py'
    assert script.is_file() and 'lenia_demo.py' in (workspace / 'README.md').read_text()
    outputs = []
    for steps in (0, 3):
        executed = subprocess.run([sys.executable, '-I', str(script), '--size', '12', '--steps', str(steps)],
                                  cwd=workspace, capture_output=True, text=True, timeout=20, check=True)
        result = json.loads(executed.stdout)
        assert result['size'] == 12 and result['steps'] == steps
        cells = result['cells']
        assert len(cells) == 12 and all(len(row) == 12 for row in cells)
        assert all(0 <= value <= 1 for row in cells for value in row)
        assert abs(result['mass'] - sum(map(sum, cells))) < 1e-10
        outputs.append(result)
    assert outputs[0]['cells'] != outputs[1]['cells'], 'The example must compute new generations'
    return {'size': 12, 'steps': 3, 'initial_mass': outputs[0]['mass'], 'final_mass': outputs[1]['mass']}


def exercise_browser(client, root, source, request):
    """Exercise the production module using only the already authenticated local origin."""
    from playwright.sync_api import sync_playwright, expect
    from management_portal.hatg.catalog import instruction_catalog
    from urllib.parse import urlsplit

    origin = client.origin
    blocked = []
    release_receipts = []
    page_errors = []
    responses = []
    desired = {'name': 'Browser installation config', 'version': 'browser-acceptance',
               'source': str(source), 'destination': str(root / 'browser-unused-output')}
    with sync_playwright() as playwright:
        options = {'headless': True, 'args': ['--no-sandbox']}
        if not Path(playwright.chromium.executable_path).is_file():
            available = sorted((Path.home() / '.cache/ms-playwright').glob(
                'chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell'))
            assert available, 'Install a Chromium binary before running browser acceptance'
            options['executable_path'] = str(available[-1])
        browser = playwright.chromium.launch(**options)
        try:
            context = browser.new_context(service_workers='block')
            context.add_cookies([{'name': cookie.name, 'value': cookie.value, 'url': origin,
                                 'httpOnly': cookie.has_nonstandard_attr('HttpOnly'),
                                 'secure': cookie.secure}
                                for cookie in client.cookies])

            config_instructions = {'ListReleaseConfigurations', 'SaveReleaseConfiguration'}
            allowed_instructions = {name for name, item in instruction_catalog().items() if not item.mutates}
            allowed_instructions.add('SaveReleaseConfiguration')

            def local_only(route):
                url = urlsplit(route.request.url)
                if f'{url.scheme}://{url.netloc}' != origin:
                    blocked.append({'path': url.path, 'reason': 'external origin'})
                    route.abort()
                    return
                if url.path == '/api/instructions/execute' and route.request.method == 'POST':
                    instruction = route.request.post_data_json.get('instruction', '')
                    if instruction not in allowed_instructions:
                        blocked.append({'path': url.path, 'instruction': instruction})
                        route.abort()
                        return
                if url.path == '/api/workbenches/release' and route.request.method == 'POST':
                    operation = route.request.post_data_json.get('operation')
                    if operation != 'configs.list':
                        blocked.append({'path': url.path, 'operation': operation})
                        route.abort()
                        return
                route.continue_()

            context.route('**/*', local_only)
            page = context.new_page()
            page.on('pageerror', lambda error: page_errors.append(str(error)))

            def observe(response):
                path = urlsplit(response.url).path
                if path == '/api/instructions/execute' and response.request.method == 'POST':
                    instruction = response.request.post_data_json.get('instruction')
                    if instruction in config_instructions:
                        release_receipts.append({'instruction': instruction, 'status': response.status})
                if path in {'/api/workbenches/native', '/static/minimal_installation.js'}:
                    responses.append({'path': path, 'status': response.status})

            page.on('response', observe)
            assert page.goto(origin + '/development', wait_until='domcontentloaded').status == 200
            expect(page.get_by_role('heading', name='开始使用 Portal', exact=True)).to_be_visible()
            expect(page.locator('[data-installation-view="development"]')).to_be_visible()
            assert page.goto(origin + '/development?view=packaging', wait_until='domcontentloaded').status == 200
            panel = page.locator('[data-installation-view="packaging"]')
            expect(panel.get_by_role('heading', name='发行配置', exact=True)).to_be_visible()
            expect(panel.get_by_text('尚无发行配置', exact=True)).to_be_visible()
            for name, value in desired.items():
                panel.locator(f'input[name="{name}"]').fill(value)
            panel.locator('select[name="platform"]').select_option('linux')
            panel.get_by_role('button', name='保存配置', exact=True).click()
            expect(panel.get_by_role('status')).to_have_text('配置已保存。')
            expect(panel.get_by_role('listitem')).to_have_text([desired['name']])
            assert page.reload(wait_until='domcontentloaded').status == 200
            expect(page.locator('[data-installation-view="packaging"] li')).to_have_text([desired['name']])
            assert not blocked, blocked
            assert not page_errors, page_errors
            assert all(item['status'] == 200 for item in release_receipts + responses)
            operations = [item['instruction'] for item in release_receipts]
            assert operations.count('SaveReleaseConfiguration') == 1, operations
            assert operations.count('ListReleaseConfigurations') >= 3, operations
            assert any(item['path'] == '/static/minimal_installation.js' for item in responses)

            def release(operation):
                return request('POST', '/api/workbenches/release', json={
                    'panel': 'packaging', 'operation': operation, 'arguments': {}}).json()

            configurations = release('configs.list')['configs']
            assert len(configurations) == 1
            saved = configurations[0]
            assert saved['name'] == desired['name'] and saved['created_by'] == 'seed_admin'
            for field in ('version', 'source', 'destination'):
                assert saved['snapshot'][field] == desired[field]
            assert saved['snapshot']['target_platforms'] == ['linux']
            assert release('runs.list')['runs'] == []
            assert request('GET', '/api/workbenches').json()['workbenches'] == []
            assert not Path(desired['destination']).exists()
            return {'engine': 'chromium', 'welcome_visible': True, 'packaging_form_visible': True,
                    'form_save_visible': True, 'persisted_after_reload': True,
                    'saved_fields_verified': sorted(desired), 'release_http': release_receipts,
                    'module_and_native_http': responses, 'page_errors': page_errors,
                    'blocked_requests': blocked, 'release_runs_started': False}
        finally:
            browser.close()


def exercise(root, include_examples, engineering, *, browser_only=False):
    from tests.core.management_common.postgres_test_database import start_disposable_cluster
    # No inherited service addresses or execution credentials reach any child.
    dsn = start_disposable_cluster()
    configure(root, dsn)
    from tests.support.instance_test_support import write_instance
    from management_common.instance.manifest import load
    from scripts.tfi_release_install import (
        copy_area_content, digest, directory_replacements, initialize_features, validate_engineering, write_secret,
    )

    manifest, bundle = validate_engineering(engineering)
    assert manifest['include_examples'] is include_examples
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    write_instance(root / 'instance', code=root / 'installed/code')
    document_path = root / 'instance/instance.json'
    document = json.loads(document_path.read_text())
    document['seed_version'] = manifest['run_id']
    document['network']['entry_port'] = port
    document['deployments']['release']['web_port'] = port
    document_path.write_text(json.dumps(document))
    instance = load()
    copy_area_content(manifest, bundle, instance, directory_replacements(manifest, instance.code_root()))
    (instance.directory('runtime') / 'tmp').mkdir(parents=True, exist_ok=True)
    write_secret(instance.directory('secrets') / 'postgres.env', 'PORTAL_DATABASE_URL=' + dsn + '\n')
    import psycopg
    with psycopg.connect(dsn) as connection:
        connection.execute((bundle / manifest['database']['path']).read_text())
    init = initialize_features(instance, engineering, manifest)
    assert init['work_dispatched'] is False
    print(json.dumps({'engineering_sha256': digest(engineering),
                      'code_sha256': manifest['code']['sha256'],
                      'imported_database_sha256': manifest['database']['sha256'],
                      'installed_owner_sequence': ['initialize-seed', 'verify-frozen', 'initialize']},
                     ensure_ascii=False), flush=True)
    from management_portal.resources import get_resource_service
    from management_common.postgres.database import close_all_database_pools
    import atexit
    def close_owners():
        get_resource_service()._index().adapter_layer.stop(timeout=10)
        close_all_database_pools()
    atexit.register(close_owners)

    origin = f'http://127.0.0.1:{port}'
    from scripts.portal_setup import first_admin
    setup_output = io.StringIO()
    with redirect_stdout(setup_output):
        first_admin(SimpleNamespace(username='seed_admin', display_name='Seed administrator',
                                   url=origin, if_needed=False))
    invitation = setup_output.getvalue().split('#invite=')[1].split()[0]
    password = secrets.token_urlsafe(24)
    evidence = []
    with tempfile.TemporaryFile(mode='w+') as errors:
        web = subprocess.Popen([sys.executable, '-m', 'tests.fixtures.minimal_seed_web', 'serve', str(root), str(port)],
                               stdout=errors, stderr=errors, env=os.environ.copy())
        try:
            with HttpClient(origin) as client:
                # Cold Resource indexing precedes even the construction of the
                # HTTP server. Give each stage its own bounded readiness check.
                owner_deadline = time.monotonic() + 120
                while not (root / 'owners-ready').exists():
                    if web.poll() is not None or time.monotonic() >= owner_deadline:
                        raise AssertionError(f'isolated owners did not become ready (exit={web.poll()})')
                    time.sleep(.2)
                deadline = time.monotonic() + 60
                while True:
                    try:
                        response = client.get('/api/auth/setup-status')
                        if response.status_code == 200:
                            break
                        last = f'HTTP {response.status_code}'
                    except (URLError, TimeoutError) as exc:
                        last = str(exc)
                    if web.poll() is not None or time.monotonic() >= deadline:
                        raise AssertionError(f'isolated Web did not become ready (exit={web.poll()}, last={last})')
                    time.sleep(.2)

                def request(method, path, expected=200, **kwargs):
                    response = client.request(method, path, **kwargs)
                    receipt = {'method': method, 'path': path, 'status': response.status_code}
                    if path == '/api/instructions/execute':
                        receipt['instruction'] = kwargs['json']['instruction']
                    if not path.startswith('/static/'):
                        evidence.append(receipt)
                    assert response.status_code == expected, (method, path, response.status_code, response.text[:1500])
                    return response

                assert request('GET', '/api/auth/setup-status').json()['configured'] is False
                assert request('GET', '/api/me', 401).json()['error']
                assert '<html' in request('GET', '/join').text.lower()
                preview = request('POST', '/api/auth/invitations/preview',
                                  json={'invitation_secret': invitation}).json()
                assert preview['username'] == 'seed_admin' and preview['first_admin'] is True
                enrolled = request('POST', '/api/auth/invitations/accept', 201,
                                   json={'invitation_secret': invitation, 'password': password}).json()
                assert enrolled['username'] == 'seed_admin'
                assert enrolled['administrator']['granted'] is True
                assert 'error' not in enrolled['personal_ama'], enrolled
                assert enrolled['personal_ama']['resident_id'].startswith('resident_')
                request('POST', '/api/auth/invitations/accept', 400,
                        json={'invitation_secret': invitation, 'password': password})
                assert request('GET', '/api/auth/setup-status').json()['configured'] is True
                denied = request('POST', '/login', 302, data={'username': 'seed_admin', 'password': 'incorrect'})
                assert denied.headers['location'] == '/login?error=1'
                assert not client.cookies
                logged_in = request('POST', '/login', 302, data={'username': 'seed_admin', 'password': password})
                assert logged_in.headers['location'] == '/' and client.cookies
                me = request('GET', '/api/me').json()
                assert me['username'] == 'seed_admin'
                assert me['access']['user_category'] == 'portal_admin'
                assert "permission_system" not in me["access"]
                if browser_only:
                    result = exercise_browser(client, root, instance.code_root(), request)
                    print(json.dumps({'http': evidence, 'browser': result}, ensure_ascii=False))
                    return
                home = request('GET', '/').text
                frontend = json.loads(re.search(r'window\.__PORTAL_FRONTEND__=Object\.freeze\((.*?)\);', home)[1])
                assets = PageAssets()
                assets.feed(home)
                entrypoints = ({entry['href'] for entry in frontend['navigation']}
                               | {entry['path'] for entry in frontend['workbenches'].values()}
                               | {'/projects', '/resource/knowledge', '/lineage', '/workbenches', '/development?view=packaging'})
                for path in sorted(entrypoints):
                    page = request('GET', path)
                    assert 'text/html' in page.headers['content-type'] and '<html' in page.text.lower(), path
                    assets.feed(page.text)
                assert assets.paths
                for path in sorted(assets.paths):
                    asset = request('GET', path)
                    assert asset.text and 'text/html' not in asset.headers['content-type'], path
                assert isinstance(request('GET', '/api/workbenches').json()['workbenches'], list)
                failures = []
                native_results = {}
                installation_assets = set()
                for path in ('/api/workbenches/native?name=development',
                             '/api/workbenches/native?name=development&panel=packaging',
                             '/development/native-views?view=test', '/development/native-views?view=wall'):
                    body = request('GET', path).json()
                    native_results[path] = {'status': 200, 'body': body}
                    if path.startswith('/api/workbenches/native'):
                        assert body.get('workbench') or body.get('installation_view'), (path, body)
                        # A new instance has no activated business team or Workbench.
                        assert body.get('workbench') is None, (path, body)
                        view = body['installation_view']
                        assert view['schema'] == 'tfi.installation-view'
                        assert view['view'] == ('packaging' if 'panel=packaging' in path else 'development')
                        assert not ({'workbench_id', 'published_revision', 'application',
                                     'application_build', 'bindings'} & set(view)), view
                        # The approved code-owned view uses its real ES module to
                        # construct the content in the existing /development HTML.
                        module = view['module']
                        assert module == '/static/minimal_installation.js'
                        script = request('GET', module)
                        assert script.text and 'javascript' in script.headers['content-type']
                        assert not re.search(r'(?:resident|lineage|workbench|repo|event_source|fbi)_[0-9a-f]{12}', script.text)
                        assert 'runs.start' not in script.text
                        installation_assets.add(module)
                    else:
                        assert body.get('html', '').strip(), (path, body)

                def release(operation, arguments=None):
                    response = request('POST', '/api/workbenches/release', json={
                        'panel': 'packaging', 'operation': operation, 'arguments': arguments or {}})
                    evidence[-1]['operation'] = operation
                    return response.json()

                assert release('configs.list')['configs'] == []
                assert release('runs.list')['runs'] == []
                snapshot = {'version': 'acceptance-example', 'source': str(instance.code_root()),
                            'destination': str(root / 'unused-output'), 'target_platforms': ['linux'],
                            'projects': [], 'lineages': [], 'projections': [], 'resource_types': [],
                            'feature_states': {}, 'permission_selection': {'enabled': True}}
                arguments = {'config_id': 'first-installation-config', 'name': 'First installation configuration',
                             'snapshot': snapshot}
                envelope = {'instruction': 'SaveReleaseConfiguration', 'arguments': arguments,
                            'idempotency_key': 'first-installation-save'}
                for attempt in range(2):
                    receipt = request('POST', '/api/instructions/execute', json=envelope).json()
                    assert receipt['status'] == 'committed', receipt
                    assert receipt['result'] == {'config_id': arguments['config_id'], 'name': arguments['name']}
                saved = release('configs.get', {'config_id': arguments['config_id']})['config']
                assert saved['config_id'] and saved['created_by'] == 'seed_admin'
                assert saved['name'] == 'First installation configuration'
                for key in ('version', 'source', 'destination', 'target_platforms'):
                    assert saved['snapshot'][key] == snapshot[key], saved
                listed = release('configs.list')['configs']
                assert len(listed) == 1 and listed[0] == saved
                assert release('configs.get', {'config_id': saved['config_id']})['config'] == saved
                targets = release('targets', {'snapshot': saved['snapshot']})
                assert targets['schema'] == 'tfi.distribution-targets'
                assert {item['id'] for item in targets['targets']} == {'linux', 'windows', 'macos'}
                assert targets['resolution']['selected_targets'] == ['linux']
                assert targets['resolution']['support_matrix']
                assert all(item['verification'] == 'not_run' for item in targets['resolution']['support_matrix'])
                assert release('runs.list')['runs'] == [], 'Saving configuration must not start a run'
                assert not (root / 'unused-output').exists()
                # Native installation views must not silently manufacture resources.
                assert request('GET', '/api/workbenches').json()['workbenches'] == []
                # The seed registers projects before there are any users.
                # Becoming an administrator later does not confer project access.
                from management_portal.permission_system.par import PARPermissions
                from management_portal.permission_system.engine.model import PERMIT, Entry
                from management_portal.permission_system.engine.store import new_entry_id
                expected_projects = {project['id'] for project in manifest['minimal_seed']['projects']}
                permissions = PARPermissions().current()[1].store
                with permissions.transaction() as connection:
                    permissions.add(connection, [Entry(new_entry_id(), PERMIT, 'seed_admin', '@read', project_id)
                                                 for project_id in sorted(expected_projects)])
                import yaml
                packaged_knowledge = bundle / manifest['files']['projects'] / 'AI员工/knowledge_base'
                documents = [yaml.safe_load(path.read_text().split('---', 2)[1])
                             for path in packaged_knowledge.glob('*/*.md')]
                assert documents, packaged_knowledge
                expected_knowledge = {document['kb_id'] for document in documents}
                index = request('GET', f'/knowledge/api/index?refresh=1&wait=20&limit={len(documents) + 1}').json()
                expected_counts = dict(Counter(document['type'] for document in documents))
                def instruction(name, arguments):
                    result = request('POST', '/api/instructions/execute',
                                     json={'instruction': name, 'arguments': arguments}).json()
                    assert result['status'] == 'committed', result
                    return result['result']
                projects = instruction('ListProjects', {})
                assert {project['project_id'] for project in projects['projects']} == expected_projects
                assert ('元胞自动机研究' in expected_projects) is include_examples
                assert all(project['lineage_count'] == project['resident_count'] == 0
                           for project in projects['projects'])
                for project_id in sorted(expected_projects):
                    project = instruction('GetProject', {'project_id': project_id})
                    assert project['project']['resource_id'] == project_id
                    assert project['summary']['exists'] and project['summary']['text'].strip()
                    if project_id == 'AI员工':
                        if project['resource_counts'] != expected_counts:
                            failures.append({'check': 'project_knowledge_counts',
                                             'expected': expected_counts, 'actual': project['resource_counts']})
                example_workspace = instance.area('projects') / '元胞自动机研究/workspace'
                example_result = exercise_example(example_workspace) if include_examples else None
                if not include_examples:
                    assert not example_workspace.exists()
                assert len(index['items']) == len(expected_knowledge) == len(documents)
                for address in (sorted(expected_knowledge)[0], next(
                        document['kb_id'] for document in documents if document['type'] == 'decision')):
                    item = instruction('ReadResource', {'address': address})
                    assert address in item.get('text', ''), item
                assert {item['kb_id'] for item in index['items']} == expected_knowledge, index
                print(json.dumps({'http': evidence, 'include_examples': include_examples,
                                  'knowledge_count': len(index['items']),
                                  'projects': sorted(expected_projects), 'static_assets': len(assets.paths),
                                  'entrypoints': sorted(entrypoints), 'first_admin': True,
                                  'personal_ama': True,
                                  'failures': failures, 'offline_example': example_result,
                                  'installation_assets': sorted(installation_assets),
                                  'native_results': native_results,
                                  'release_config_persisted': True, 'release_runs_started': False}, ensure_ascii=False))
                assert not failures, failures
        except BaseException:
            errors.seek(0)
            print(errors.read()[-16000:], file=sys.stderr)
            print(json.dumps({'http': evidence}, ensure_ascii=False), file=sys.stderr)
            raise
        finally:
            web.terminate()
            try:
                web.wait(timeout=20)
            except subprocess.TimeoutExpired:
                web.kill()
                web.wait(timeout=5)


def main():
    if sys.argv[1] == 'serve':
        serve(Path(sys.argv[2]), int(sys.argv[3]))
    else:
        exercise(Path(sys.argv[1]), sys.argv[2] == 'include', Path(sys.argv[3]),
                 browser_only=sys.argv[2] == 'browser')


if __name__ == '__main__':
    main()
