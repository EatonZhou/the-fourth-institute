"""Exercise a real Windows EXE: install, create a temporary instance, test, retire.

Each case installs the program into a disposable directory; the launcher creates
the default instance at the installer's default location and registers it; the
case retires it at the end. Run only on a disposable Windows runner. No external
AI account is registered and no inference is requested. The receipt never
contains passwords or invitations.
"""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


INSTANCE = 'example_instance'


def registered_instance(platform):
    """The default instance as the installed code's host registry records it, or None."""
    probe = ("import sys,json;sys.path.insert(0,sys.argv[1]);from management_common import host_instances;"
             "r=host_instances.read_registry();i=host_instances.find(sys.argv[2]) if sys.argv[2] in r else None;"
             "print(json.dumps(i and {'root':str(i.root),'manifest':i.document}))")
    result = subprocess.run([sys.executable, '-c', probe, str(Path(platform) / 'code'), INSTANCE],
                            capture_output=True, text=True, check=True, timeout=30)
    return json.loads(result.stdout)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


class LocalModelApi:
    """A loopback-only protocol fixture; never a real model or credential."""
    model = 'deepseek-v4-flash'
    reply = 'Native API round trip confirmed.'

    def __init__(self):
        self.models = []
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.models.append(payload.get('model'))
                body = json.dumps({'id': 'native-fixture', 'object': 'chat.completion',
                    'model': owner.model, 'choices': [{'index': 0, 'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': owner.reply}}],
                    'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def register(self, instruction):
        created = instruction('CreateModelApi', {'api_id': 'native_api_only', 'provider': 'deepseek',
            'base_url': f'http://127.0.0.1:{self.server.server_port}/v1',
            'default_model': self.model, 'secret': 'disposable-native-fixture'})
        check(any(account.get('account_id') == 'native_api_only'
                  and account.get('provider') == 'provider_api'
                  and account.get('config', {}).get('api_id') == 'native_api_only'
                  for account in created.get('accounts', [])),
              'CreateModelApi did not provision its direct execution account')
        accounts = instruction('ListProviderAccounts', {})['accounts']
        # API registration also creates compatible native Harness routes.
        # Isolation is about their credential source, not their Provider name.
        created_ids = {account['account_id'] for account in created['accounts']}
        check({account.get('account_id') or account.get('id') for account in accounts} == created_ids
              and all(account.get('registration', {}).get('kind') == 'api_profile'
                      and account['registration'].get('config', {}).get('api_id') == 'native_api_only'
                      for account in accounts),
              'API-only fixture unexpectedly has an account outside its disposable Model API')

    def chat(self, instruction, resident_id):
        sent = instruction('DeliverMessage', {'resident_id': resident_id,
            'message': {'content_parts': [{'type': 'text', 'text': 'Reply with the native test confirmation.'}]}})
        message_id = sent['message_id']
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = instruction('GetInputState', {'resident_id': resident_id, 'message_id': message_id})['input_state']
            check(state.get('state') not in ('failed', 'cancelled'), 'API chat input failed: ' + str(state.get('error', '')))
            if state.get('state') == 'completed':
                break
            time.sleep(1)
        else:
            raise RuntimeError('API chat never completed: ' + str(state.get('state')))
        conversation = instruction('GetConversation', {'resident_id': resident_id, 'input_message_id': message_id})
        check(any(self.reply in part.get('text', '') for item in conversation['messages']
                  if item.get('role') != 'user' for part in item.get('content_parts', [])),
              'API reply was not projected into Chat')
        check(self.models and set(self.models) == {self.model}, 'API received an inherited or incorrect model')

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def select_execution_route(instruction, resident_id, provider, account_id, model=None):
    """Select a disposable account and wait until its session binding is live."""
    arguments = {'resident_id': resident_id, 'provider': provider, 'account_id': account_id}
    if model:
        arguments['model'] = model
    requested = instruction('RestartSession', arguments)
    restart_id = str(requested.get('restart_id') or requested.get('operation_id') or '')
    check(restart_id, 'RestartSession did not return a restart ID')

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        state = instruction('GetSessionRestart', {'resident_id': resident_id})
        check(state.get('restart_id') == restart_id,
              'Session selection was replaced by a different restart')
        status = state.get('status')
        if status in ('completed', 'failed', 'cancelled'):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError('Session account selection never completed: ' + str(state.get('phase') or status))

    check(status == 'completed', 'Session account selection failed: ' + str(state))
    target = state.get('target_session') or {}
    check(target.get('provider') == provider and target.get('account_id') == account_id,
          'Session account selection completed for a different route: ' + str(target))


def worker(platform, phase):
    sys.path.insert(0, str(platform / 'code'))
    from scripts.tfi_windows_launcher import DefaultStartup, stop_all
    if phase in {'initialize', 'reopen', 'legacy-reopen'}:
        # Discard the URL: it contains the private first-administrator invitation.
        flow = DefaultStartup(platform, progress=lambda text: print(text, flush=True))
        if phase == 'legacy-reopen':
            # Previous release already reused healthy services, but always
            # spawned setup processes. Compare that path on the same instance.
            flow.account_configured = lambda *args: False
        started = time.monotonic()
        flow.run()
        report = {'phase': phase, 'flow_seconds': round(time.monotonic() - started, 3),
                  'stages': flow.timings}
        (flow.log_path.parent / 'startup-last.json').write_text(json.dumps(report), encoding='utf-8')
    elif phase == 'desktop':
        # Run the installed pythonw/Tk desktop entry, including its lock, splash,
        # worker thread, event polling and normal close. Replace only the final
        # browser handoff; do not open an external browser in the batch session.
        from scripts import tfi_windows_launcher as launcher
        flows, opened = [], []
        class MeasuredStartup(DefaultStartup):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                flows.append(self)
        launcher.DefaultStartup = MeasuredStartup
        launcher.webbrowser.open = lambda url: opened.append(url) or True
        sys.argv = [str(platform / 'code/scripts/tfi_windows_launcher.py')]
        started = time.monotonic()
        launcher.main()
        check(len(flows) == 1 and len(opened) == 1, 'Desktop did not hand off to the browser')
        flow = flows[0]
        check(opened == [flow.entry_url(flow.instance()) + '/'], 'Configured desktop opened an unexpected page')
        report = {'phase': phase, 'flow_seconds': round(time.monotonic() - started, 3),
                  'stages': flow.timings, 'tk_browser_handoff': 'passed'}
        (flow.log_path.parent / 'startup-last.json').write_text(json.dumps(report), encoding='utf-8')
    elif phase == 'cleanup':
        # Stop and delete service definitions; the instance and its data stay.
        stop_all(platform, unregister=True)
    else:
        # Retire the disposable instance: definitions, registration and root go.
        from scripts.tfi_windows_launcher import command
        subprocess.run(command(platform, 'retire', '--instance', INSTANCE), check=True, timeout=300)


def run_worker(platform, phase, log):
    argv = [platform / ('dependencies/python/pythonw.exe' if phase == 'desktop' else 'dependencies/python/python.exe'),
            platform / 'code/scripts/windows/native_smoke.py',
            '--platform', platform, '--phase', phase]
    started = time.monotonic()
    with log.open('a', encoding='utf-8') as output:
        subprocess.run(list(map(str, argv)), stdout=output, stderr=subprocess.STDOUT,
                       timeout=900 if phase == 'initialize' else 180, check=True)
    if phase not in {'cleanup', 'retire'}:
        report = json.loads((platform / '.build/windows/logs/startup-last.json').read_text(encoding='utf-8'))
        report['process_seconds'] = round(time.monotonic() - started, 3)
        return report


def exercise(exe, root, included, evidence):
    check(not root.exists(), 'Native smoke requires a new directory')
    log = evidence / ('full.log' if included else 'base.log')
    argv = [str(exe), '/S', *([] if included else ['/NOEXAMPLES'])]
    # NSIS requires /D= as an unquoted final command-line tail, including spaces.
    command = subprocess.list2cmdline(argv) + ' /D=' + str(root)
    subprocess.run(command, executable=str(exe), check=True, timeout=300)
    check((root / 'windows-package.json').is_file(), 'NSIS did not install the payload')
    check(registered_instance(root) is None, 'The disposable runner already has a registered default instance')
    succeeded = False
    api = None
    instance_root = None
    try:
        initial_startup = run_worker(root, 'initialize', log)
        created = registered_instance(root)
        check(created is not None, 'The launcher did not register the default instance')
        instance_root = Path(created['root'])
        manifest_path = instance_root / 'instance.json'
        check(not instance_root.is_relative_to(root), 'The instance root is inside the program directory')
        check(created['manifest']['deployments']['release']['code_root'] == str((root / 'code').resolve()),
              'The instance does not run the installed code')
        manifest = json.loads((root / '.build/w/engineering/manifest.json').read_text(encoding='utf-8'))
        check(manifest['include_examples'] is included, 'NSIS selected the wrong example')
        check(not (instance_root / 'runtime/creation.json').exists(), 'Instance creation did not complete')
        base = f"http://127.0.0.1:{created['manifest']['network']['entry_port']}"
        client = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

        def request(path, payload=None, form=False):
            data = None if payload is None else (urlencode(payload) if form else json.dumps(payload)).encode()
            headers = {'Origin': base}
            if data is not None:
                headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
            with client.open(Request(base + path, data=data, headers=headers), timeout=30) as response:
                body = response.read()
                return json.loads(body) if 'application/json' in response.headers.get('Content-Type', '') else body

        # The initializing parent has exited. Services must remain usable.
        for _ in range(15):
            request('/api/health')
            check(b'<html' in request('/login').lower(), 'Login page is not HTML')
            time.sleep(2)
        private_link = instance_root / 'secrets/first-admin-link.txt'
        link = private_link.read_text(encoding='utf-8')
        invitation = link.split('#invite=', 1)[1].split()[0]
        password = secrets.token_urlsafe(18) + 'aA9!'
        registered = request('/api/auth/invitations/accept',
                             {'invitation_secret': invitation, 'password': password})
        ama = registered.get('personal_ama', {})
        check(registered.get('administrator', {}).get('granted'), 'First administrator was not granted')
        check(ama.get('resident_id') and not ama.get('error'), 'First registration could not provision AMA')
        request('/login', {'username': registered['username'], 'password': password}, form=True)
        me = request('/api/me')
        check(me.get('username') == registered['username'], 'Password login did not persist a session')
        legacy_startup = run_worker(root, 'legacy-reopen', log)
        before_reopen = manifest_path.read_bytes()
        def process_identity():
            return {p.name: {k: v for k, v in json.loads(p.read_text(encoding='utf-8')).items()
                             if k in ('pid', 'created', 'child_pid', 'child_created')}
                    for p in instance_root.glob('runtime/*.process.json')}
        before_processes = process_identity()
        warm_startups = [run_worker(root, 'reopen', log) for _ in range(3)]
        check(all([s['stage'] for s in r['stages']] == ['running_check', 'account_check']
                  for r in warm_startups), 'Healthy reopen unexpectedly started services')
        desktop_startups = [run_worker(root, 'desktop', log) for _ in range(3)]
        check(all([s['stage'] for s in r['stages']] == ['running_check', 'account_check']
                  for r in desktop_startups), 'Desktop did not use the healthy reopen path')
        check(manifest_path.read_bytes() == before_reopen, 'Healthy reopen rewrote the instance manifest')
        check(process_identity() == before_processes, 'Healthy reopen replaced a service process')
        def instruction(name, arguments):
            response = request('/api/instructions/execute', {'instruction': name, 'arguments': arguments})
            check(not response.get('error') and response.get('status') == 'committed', name + ' failed')
            return response['result']
        # Enrollment intentionally returns only the AMA identity. Inspect its
        # authenticated graph for the personal Family instead of expecting an
        # internal provision result in the public registration response.
        graph = instruction('GetLineage', {'lineage_id': ama['lineage_id']})['lineage']
        families = [b['family'] for b in graph.get('function_blocks', [])
                    if (b.get('family') or {}).get('personal_ama_id') == ama['resident_id']]
        check(len(families) == 1 and families[0].get('facade'), 'Personal Family was not created')
        facade_id = families[0]['facade']
        for name, arguments in [('GetProject', {'project_id': 'AI员工'}),
                                       *([('GetProject', {'project_id': '元胞自动机研究'})] if included else []),
                                       ('GetConversation', {'resident_id': ama['resident_id']}),
                                       ('GetConversation', {'resident_id': facade_id})]:
            instruction(name, arguments)
        api = LocalModelApi()
        api.register(instruction)
        select_execution_route(instruction, ama['resident_id'], 'provider_api',
                               'native_api_only', api.model)
        instruction('UpdateResidentSettings', {'resident_id': ama['resident_id'],
                                               'changes': {'agent_harness': {}}})
        api.chat(instruction, ama['resident_id'])
        catalog = request('/api/agent-workbench/agent-runtime-catalog?' + urlencode({'resident_id': ama['resident_id']}))
        check(catalog['backend'] == 'provider_api' and catalog['models'] == [api.model],
              'Default-only API catalog differs from the executing account')
        instruction('UpdateResidentSettings', {'resident_id': ama['resident_id'], 'changes': {'model': api.model}})
        marker = instance_root / 'data/features/native-restart-marker.txt'
        marker.write_text('Preserve this installation and its registered user', encoding='utf-8')
        run_worker(root, 'cleanup', log)
        cold_startup = run_worker(root, 'desktop', log)
        startup = {'initial_install': initial_startup, 'legacy_reopen': legacy_startup,
                   'warm_reopens': warm_startups, 'desktop_reopens': desktop_startups,
                   'cold_restart': cold_startup}
        (evidence / ('full-startup.json' if included else 'base-startup.json')).write_text(
            json.dumps(startup, indent=2), encoding='utf-8')
        check(registered_instance(root) == created, 'Restart changed instance identity')
        check(marker.is_file(), 'Restart lost user data')
        request('/login', {'username': registered['username'], 'password': password}, form=True)
        check(request('/api/me').get('username') == registered['username'], 'Restart lost the account')
        api.chat(instruction, ama['resident_id'])
        # Exercise the installed isolated index worker with the actual Chinese
        # path. -I ignores the fixture's PYTHONUTF8 environment setting.
        change_request = {'since': 0, 'files': [str(marker)], 'paths': [str(marker)]}
        changed = subprocess.run(
            [str(root / 'dependencies/python/python.exe'), '-I',
             str(root / 'code/management_portal/resources/resource_source_changes.py')],
            input=json.dumps(change_request, ensure_ascii=False).encode('utf-8'),
            capture_output=True, timeout=30, check=True,
        )
        check(json.loads(changed.stdout)['changed'] == [str(marker)],
              'Installed index worker did not preserve a Chinese path')
        for component in ('resource', 'society', 'web'):
            component_log = instance_root / 'runtime' / (component + '.log')
            check(component_log.is_file(), component + ' did not write a runtime log')
            content = component_log.read_text(encoding='utf-8', errors='replace')
            for error in ('resource index refresh failed:', 'SocietyService coordinator failed:',
                          'TooManyRemoved', 'UnicodeEncodeError'):
                check(error not in content, component + ' background error: ' + error)
        succeeded = True
        return {'include_examples': included, 'status': 'passed', 'registration_ama_chat': 'passed',
                'instance_outside_program_directory': 'passed', 'retired': 'passed',
                'launcher_exit_service_survival': 'passed', 'unregister_restart_preserves_data': 'passed',
                'chinese_index_worker': 'passed', 'background_error_check': 'passed',
                'api_only_chat_restart': 'passed', 'api_default_model': api.model,
                'healthy_reopen': 'passed', 'silent_uninstall': 'passed', 'startup_timings': startup}
    except Exception:
        # Distinguish loader failure from initdb's restricted-token re-execution;
        # only public version output and exit codes from this disposable fixture.
        failed = registered_instance(root)
        if failed is not None:
            pg_bin = failed['manifest']['dependencies']['postgres']['bin']
            for name in ('postgres', 'initdb', 'pg_ctl', 'psql'):
                result = subprocess.run([str(Path(pg_bin) / (name + '.exe')), '--version'],
                                        capture_output=True, timeout=30)
                print(name, 'version probe:', result.returncode,
                      (result.stdout + result.stderr).decode('utf-8', errors='replace'), flush=True)
        raise
    finally:
        # Never leave the disposable instance behind, including failed creations:
        # retire stops its processes, deletes definitions, registration and root.
        current = registered_instance(root)
        if current is not None:
            instance_root = Path(current['root'])
            if instance_root.is_dir():
                case = 'full' if included else 'base'
                for component_log in instance_root.glob('runtime/*.log'):
                    tail = component_log.read_text(encoding='utf-8', errors='replace').splitlines()[-80:]
                    (evidence / f'{case}-component-{component_log.name}').write_text('\n'.join(tail), encoding='utf-8')
            try:
                run_worker(root, 'retire', log)
                check(registered_instance(root) is None and not (instance_root and instance_root.exists()),
                      'Retire left the instance registered or its root on disk')
            except Exception:
                if succeeded:
                    raise
                print('Native retire also failed; see the component log', file=sys.stderr)
        if api is not None:
            api.close()
        if succeeded:
            # Run the uninstaller outside its target directory and wait for that
            # exact process. NSIS's usual self-copy would detach the actual work.
            # A /S notification without /SD used to wait forever in Session 0.
            uninstaller = evidence / ('full-uninstall.exe' if included else 'base-uninstall.exe')
            shutil.copyfile(root / 'Uninstall.exe', uninstaller)
            command = subprocess.list2cmdline([str(uninstaller), '/S']) + ' _?=' + str(root)
            try:
                subprocess.run(command, executable=str(uninstaller), check=True, timeout=180)
                check(not (root / 'code').exists(), 'Silent uninstall left program code behind')
                check(not (root / 'Uninstall.exe').exists(), 'Silent uninstall left its original executable')
            finally:
                uninstaller.unlink(missing_ok=True)


def main():
    # Worker phases can be launched directly from an English Windows shell;
    # their Unicode progress must not depend on the caller's UTF-8 mode.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installer', type=Path)
    parser.add_argument('--work', type=Path)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--platform', type=Path)
    parser.add_argument('--phase', choices=('initialize', 'cleanup', 'retire', 'reopen', 'legacy-reopen', 'desktop'))
    args = parser.parse_args()
    check(sys.platform == 'win32', 'Native smoke must run on Windows')
    if args.phase:
        worker(args.platform.resolve(), args.phase)
        return
    check(all((args.installer, args.work, args.evidence)), 'Installer, work and evidence paths are required')
    import ctypes
    check(not ctypes.windll.shell32.IsUserAnAdmin(), 'Desktop smoke must run as a non-elevated user')
    args.evidence.mkdir(parents=True, exist_ok=True)
    # Deliberately unreachable proxies make an accidental dependency download fail;
    # local HTTP/RPC owners must bypass them. AI services are never called.
    os.environ.update(HTTP_PROXY='http://127.0.0.1:9', HTTPS_PROXY='http://127.0.0.1:9',
                      ALL_PROXY='http://127.0.0.1:9', NO_PROXY='127.0.0.1,localhost', PIP_NO_INDEX='1', PYTHONUTF8='1')
    rows = []
    for included in (False, True):
        root = args.work / ('中文 空格 ' + ('Lenia' if included else '基础平台'))
        rows.append(exercise(args.installer.resolve(), root.resolve(), included, args.evidence))
    with args.installer.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    receipt = {'schema': 'tfi.windows-native-smoke', 'status': 'passed', 'exe_sha256': digest,
               'process_elevated': False,
               'source_commit': os.environ.get('TFI_PACKAGE_SHA', os.environ.get('GITHUB_SHA', '')),
               'harness_source_commit': os.environ.get('GITHUB_SHA', ''), 'cases': rows,
               'network_check': 'invalid outbound proxies; local-only initialization',
               'ai_inference': 'not_requested'}
    (args.evidence / 'native-smoke.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    main()
