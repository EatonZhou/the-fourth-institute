"""Recovery observes owned trees, never substitutes a dead root for completion.

:module: operations.runtime
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from management_common.process import runtime as process_runtime
from management_common import _process_windows as windows
from management_portal.execution.accounts import login_environment
from management_portal.society_service.script_runs import service, worker, runtime, store, events, runner


@pytest.fixture
def recovery(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path)
    monkeypatch.setattr(service, 'revoke', lambda _: None)
    monkeypatch.setattr(events, 'publish', lambda _: None)
    monkeypatch.setattr(service.portal_background_jobs, 'job_alive', lambda *args: False)
    monkeypatch.setattr(service.portal_background_jobs, 'job_state', lambda *args: 'stopped')
    def create(*, unit='portal-script-run', payload=None, runner=True, **values):
        identifier = 'run'
        root = tmp_path / identifier
        root.mkdir(exist_ok=True)
        process = {'pid': 701} if runner else {}
        if payload is not None:
            process['payload'] = {'script_run_id': identifier, **payload}
        if process:
            values['identity'] = {'native_process': process}
        row = store.admit({'script_run_id': identifier, 'lineage_id': 'lineage_aaaaaaaaaaaa',
            'caller_id': 'sample_admin', 'started_at': (datetime.now(timezone.utc)-timedelta(seconds=60)).isoformat(),
            'status': 'running', 'notified': False, 'unit': unit, **values})[0]
        return row, root
    return create


@pytest.mark.parametrize('platform', ['linux', 'darwin', 'win32'])
def test_recovery_does_not_finish_when_descendants_outlive_runner(recovery, monkeypatch, platform):
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform=platform))
    row, _ = recovery(payload={'state': 'running', 'pid': 702})
    # On Linux the unit owns all descendants, including detached groups.
    if platform == 'linux':
        monkeypatch.setattr(service.portal_background_jobs, 'job_state', lambda *args: 'running')
    monkeypatch.setattr(process_runtime, 'process_tree_alive',
        lambda pid=None, tree_id=None: tree_id == 'portal-script-run-payload' if platform == 'win32' else pid == 702)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == 'running'
    assert not store.get('run')['notified']


@pytest.mark.parametrize('payload', [None, {'state': 'starting'}, {'state': 'running', 'pid': 'bad'},
                                   {'state': 'stopped', 'script_run_id': 'another'}])
def test_posix_incomplete_or_foreign_receipts_stay_unknown(recovery, monkeypatch, payload):
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform='darwin'))
    row, _ = recovery(payload=payload)
    monkeypatch.setattr(process_runtime, 'process_tree_alive', lambda *args, **kwargs: False)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == 'running'


@pytest.mark.parametrize('failure', [PermissionError('denied'), RuntimeError('status unavailable')])
def test_unavailable_native_status_never_becomes_terminal(recovery, monkeypatch, failure):
    row, _ = recovery(payload={'state': 'stopped'})
    def unavailable(*args):
        raise failure
    monkeypatch.setattr(service.portal_background_jobs, 'job_alive', unavailable)
    monkeypatch.setattr(service.portal_background_jobs, 'job_state', unavailable)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == 'running'


@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_restart_recovers_pending_unit_from_original_runner_receipt(recovery, monkeypatch, platform):
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform=platform))
    row, _ = recovery(unit='', payload={'state': 'running', 'pid': 702})
    seen = []
    monkeypatch.setattr(service.portal_background_jobs, 'job_alive', lambda *args: seen.append(args) or True)
    monkeypatch.setattr(service.portal_background_jobs, 'job_state', lambda *args: seen.append(args) or 'running')
    monkeypatch.setattr(service, 'launch_job', lambda *args, **kwargs: pytest.fail('restarted original run'))
    worker.reconcile('run', {})
    assert seen == [('portal-script-run', 701)]
    assert store.get('run')['status'] == 'running'


@pytest.mark.parametrize('timeout,status', [(None, 'lost'), (1, 'timed_out')])
@pytest.mark.parametrize('platform', ['linux', 'darwin'])
def test_confirmed_empty_payload_and_runner_allow_missing_result(recovery, monkeypatch, timeout, status, platform):
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform=platform))
    row, _ = recovery(payload={'state': 'running', 'pid': 702}, timeout_seconds=timeout)
    monkeypatch.setattr(service.portal_background_jobs, 'job_state', lambda *args: 'stopped')
    monkeypatch.setattr(process_runtime, 'process_tree_alive', lambda *args, **kwargs: False)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == status


def test_natural_result_wins_race_with_empty_tree_observation(recovery, monkeypatch):
    row, root = recovery(payload={'state': 'stopped'})
    def stopped(_):
        store.finish('run', {'status': 'succeeded', 'finished_at': service.now()})
        return 'stopped'
    monkeypatch.setattr(service, 'running_state', stopped)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == 'succeeded'


def test_restart_honors_persisted_cancellation(recovery, monkeypatch):
    row, _ = recovery(unit='', cancel_requested=True)
    stopped = []
    monkeypatch.setattr(service, '_stop_run', lambda record: stopped.append(record['script_run_id']) or True)
    worker.reconcile('run', {})
    assert stopped == ['run']
    assert store.get('run')['status'] == 'cancelled'


def test_windows_named_job_state_ignores_recycled_parent_pid(recovery, monkeypatch):
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform='win32'))
    row, _ = recovery(payload={'state': 'stopped'})
    monkeypatch.setattr(service.portal_background_jobs, 'job_alive', lambda *args: True)
    names = []
    monkeypatch.setattr(process_runtime, 'process_tree_alive', lambda pid, tree_id: names.append(tree_id) or False)
    worker.reconcile('run', {})
    assert names == ['portal-script-run', 'portal-script-run-payload']
    assert store.get('run')['status'] == 'lost'


def test_windows_validation_accepts_supported_runtime_and_rejects_unknown_platform(tmp_path, monkeypatch):
    script = tmp_path/'sample.py'; script.write_text('pass')
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform='win32'))
    assert service._validate({'path': str(script)})['runtime'] == 'python'
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform='plan9'))
    with pytest.raises(NotImplementedError):
        service._validate({'path': str(script)})


@pytest.mark.parametrize('active', [False, True])
def test_windows_readonly_tree_query_reopens_and_closes_job(monkeypatch, active):
    closed = []
    job = SimpleNamespace(active=lambda: active, close=lambda: closed.append(True))
    monkeypatch.setattr(windows.Job, 'open', lambda name: job)
    assert windows.process_tree_alive(999, tree_id='stable-run') is active
    assert closed == [True]
    monkeypatch.setattr(windows.Job, 'open', lambda name: None)
    assert not windows.process_tree_alive(999, tree_id='absent-run')


@pytest.mark.skipif(sys.platform not in {'linux', 'darwin'}, reason='POSIX native group observation')
def test_tree_observation_survives_leader_exit(tmp_path):
    pidfile = tmp_path/'child.pid'
    child = "import time,os;from pathlib import Path;Path("+repr(str(pidfile))+").write_text(str(os.getpid()));time.sleep(30)"
    parent = "import subprocess,sys,time;from pathlib import Path;subprocess.Popen([sys.executable,'-c',"+repr(child)+"]);\nwhile not Path("+repr(str(pidfile))+").exists():time.sleep(.01)\n"
    process = process_runtime.spawn_process([sys.executable, '-c', parent])
    try:
        process.wait(timeout=5)
        assert process_runtime.process_tree_alive(process)
    finally:
        process_runtime.terminate_process_tree(process, force=True)
    assert not process_runtime.process_tree_alive(process)


@pytest.mark.parametrize('provider', ['claude', 'codex'])
def test_windows_login_environment_uses_native_bootstrap_only(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(login_environment, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(login_environment, 'account_home', lambda *args: tmp_path/'account')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('SystemRoot', r'C:\Windows')
    monkeypatch.setenv('COMSPEC', r'C:\Windows\System32\cmd.exe')
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'do-not-copy')
    monkeypatch.setenv('CODEX_HOME', 'another-account')
    env = login_environment.local_login_environment(provider, 'test')
    assert env['SystemRoot'] == r'C:\Windows'
    assert env['USERPROFILE'] == str(Path.home())
    assert env['BROWSER'] == r'C:\Windows\System32\cmd.exe /d /c exit 0'
    assert '/bin/true' not in env['BROWSER'] and 'ANTHROPIC_API_KEY' not in env
    assert env['CODEX_HOME' if provider == 'codex' else 'CLAUDE_CONFIG_DIR'] == str(tmp_path/'account')
    if provider == 'claude':
        assert 'CODEX_HOME' not in env


def test_windows_failed_creation_rollback_remains_unconfirmed(monkeypatch):
    closed = []
    job = SimpleNamespace(handle=1, terminate=lambda: None, close=lambda: closed.append(True))
    def denied(*args, **kwargs):
        raise PermissionError('denied')
    process = SimpleNamespace(pid=567, _handle=99, kill=denied, wait=lambda **kwargs: None)
    monkeypatch.setattr(windows.Job, 'create', lambda *args: job)
    monkeypatch.setattr(windows.subprocess, 'Popen', lambda *args, **kwargs: process)
    monkeypatch.setattr(windows, '_api', lambda: SimpleNamespace(AssignProcessToJobObject=denied))
    with pytest.raises(process_runtime.ProcessCleanupError, match='rollback is unconfirmed'):
        windows.spawn_process(['never-resumed'])
    assert closed == [True]


@pytest.mark.parametrize('cleanup_unknown', [False, True])
def test_failed_spawn_only_finishes_when_rollback_is_known(tmp_path, monkeypatch, cleanup_unknown):
    from tests.support.script_run_process_runtime_test_support import script_fixture
    root, config = script_fixture(tmp_path, 'pass')
    error = process_runtime.ProcessCleanupError('unconfirmed') if cleanup_unknown else FileNotFoundError('missing executable')
    states = []
    monkeypatch.setattr(store, 'record_process', lambda identifier, payload: states.append(payload['state']) or True)
    monkeypatch.setattr(runner, 'http_forward', lambda config: lambda _: {})
    def failed(*args, **kwargs):
        raise error
    monkeypatch.setattr(process_runtime, 'spawn_process', failed)
    if cleanup_unknown:
        with pytest.raises(process_runtime.ProcessCleanupError):
            runner.run(config, root, observe=store.record_process)
        assert states[-1] == 'starting'
    else:
        assert runner.run(config, root, observe=store.record_process)['status'] == 'failed'
        assert states == ['starting']


def test_windows_missing_launch_proof_cannot_finish_or_cancel(recovery, monkeypatch):
    row, root = recovery(payload={'state': 'starting'})
    monkeypatch.setattr(service, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(process_runtime, 'process_tree_alive', lambda *args, **kwargs: False)
    monkeypatch.setattr(process_runtime, 'terminate_process_tree', lambda *args, **kwargs: None)
    worker.reconcile('run', {})
    assert store.get('run')['status'] == 'running'
    with pytest.raises(RuntimeError, match='without confirmed payload cleanup'):
        service.cancel('run', 'sample_admin', lineage_id=row['lineage_id'])
    assert store.get('run')['status'] == 'running'


@pytest.mark.parametrize('language', ['python', 'javascript'])
def test_runscript_tcp_relay_and_runtime_clients(tmp_path, monkeypatch, language):
    # Select the Windows transport without pretending Linux can execute Job APIs.
    # The actual runner, subprocess, authenticated relay and client code all run.
    from management_common.local_ipc import LocalListener
    from tests.support.script_runs_test_support import execute
    monkeypatch.setattr(runner, 'LocalListener', lambda path: LocalListener(path, transport='tcp'))
    if language == 'python':
        code = '''import functools
import management_common.local_ipc as ipc
ipc.connect_local = functools.partial(ipc.connect_local, transport='tcp')
from portal_script import isa, set_output
set_output(isa('GetPortalStatus'))
'''
    else:
        code = '''import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const ipc=require(process.env.PORTAL_LOCAL_IPC_MODULE), connect=ipc.connectLocal;
ipc.connectLocal=(endpoint, ready, options={})=>connect(endpoint, ready, {...options,tcp:true});
const {isa,setOutput}=require('portal-script');
setOutput(await isa('GetPortalStatus'));
'''
    result, root, calls = execute(tmp_path, language, code)
    assert result['status'] == 'succeeded', result
    assert result['outputs'] == {'caller_id': 'resident_aaaaaaaaaaaa'}
    assert calls == [{'instruction': 'GetPortalStatus', 'arguments': {}}]
    assert not (root/'payload.json').exists()


def test_pre_cutover_runner_is_drained_once(recovery):
    row, root = recovery(runner=False)
    result = root / 'result.json'
    result.write_text(json.dumps({'status': 'succeeded', 'finished_at': service.now()}))
    assert worker.reconcile('run', {}) is None
    assert store.get('run')['status'] == 'succeeded'
    assert not result.exists()


def test_database_runner_ignores_stale_file(recovery):
    row, root = recovery()
    (root / 'result.json').write_text('invalid')
    assert worker.reconcile('run', {}) is None
    assert store.get('run')['status'] == 'lost'


def test_cutover_preserves_active_owner_and_imports_final_result(recovery, tmp_path):
    from scripts.retire_script_run_receipts import retire
    identifier = 'script_run_' + 'a' * 24
    root = tmp_path / identifier
    root.mkdir()
    store.admit(dict(script_run_id=identifier, status='running', started_at=service.now(),
                     lineage_id='lineage_aaaaaaaaaaaa', caller_id='sample_admin', unit='test'))
    for key, pid in [('runner', 701), ('payload', 702)]:
        (root / (key + '.json')).write_text(json.dumps(dict(script_run_id=identifier, pid=pid, state='running')))
    assert retire(apply=True) == {'in_flight': 1, 'files': 2}
    row = store.get(identifier)
    assert service._runner_pid(row) == 701
    assert row['identity']['native_process']['payload']['pid'] == 702
    assert retire(apply=True) == {}
    (root / 'result.json').write_text(json.dumps({'status': 'succeeded', 'finished_at': service.now()}))
    assert service.collect_previous_runner(row)
    assert store.get(identifier)['status'] == 'succeeded'
    assert not list(root.glob('*.json'))
