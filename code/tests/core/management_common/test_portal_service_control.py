"""Service manager adapters keep the same Portal control contract.

:module: platform.core
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import psutil
import pytest

from management_common.portal_service_control import ServiceControl
from scripts import portal_services


def test_linux_contract_and_status():
    commands = []

    def run(*args, check=True):
        commands.append(args)
        output = "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=42\n" if "show" in args else ""
        return subprocess.CompletedProcess(args, 0, output, "")

    control = ServiceControl(platform="linux", runner=run)
    control.start("management-portal.service")
    control.restart("management-portal.service")
    control.stop("management-portal.service")
    assert control.status("management-portal.service")["pid"] == 42
    assert commands == [
        ("systemctl", "--user", "start", "management-portal.service"),
        ("systemctl", "--user", "restart", "management-portal.service"),
        ("systemctl", "--user", "stop", "management-portal.service"),
        ("systemctl", "--user", "show", "management-portal.service", "-p", "LoadState", "-p", "ActiveState", "-p", "SubState", "-p", "MainPID"),
    ]


def test_macos_launchd_contract(tmp_path):
    service = "management-portal.service"
    commands = []
    plist = tmp_path / "com.tfi.portal.management-portal.plist"
    plist.touch()
    registered = False

    def run(*args, check=True):
        nonlocal registered
        commands.append(args)
        if args[1] == "print":
            return subprocess.CompletedProcess(args, 0 if registered else 113,
                                               "state = running\n pid = 44\n" if registered else "", "")
        if args[1] == "bootstrap":
            registered = True
        if args[1] == "bootout":
            registered = False
        return subprocess.CompletedProcess(args, 0, "", "")

    control = ServiceControl(platform="darwin", runner=run, agent_root=tmp_path, uid=501)
    control.start(service)
    assert control.status(service)["pid"] == 44
    control.restart(service)
    control.stop(service)
    assert control.status(service)["active"] == "inactive"
    assert ("launchctl", "bootstrap", "gui/501", str(plist)) in commands
    assert ("launchctl", "kickstart", "-k", "gui/501/com.tfi.portal.management-portal") in commands
    assert ("launchctl", "bootout", "gui/501/com.tfi.portal.management-portal") in commands


def test_windows_scm_contract():
    commands = []
    active = set()

    def run(*args, check=True):
        commands.append(args)
        service = args[-1]
        if args[1] == "start":
            active.add(service)
        if args[1] == "stop":
            active.discard(service)
        state = "4  RUNNING" if service in active else "1  STOPPED"
        return subprocess.CompletedProcess(args, 0, f"STATE : {state}\nPID : 45\n", "")

    control = ServiceControl(platform="win32", runner=run)
    control.start("tfi-example-web", "tfi-example-worker")
    assert [command[-1] for command in commands if command[1] == "start"] == ["tfi-example-web", "tfi-example-worker"]
    assert control.status("tfi-example-web")["active"] == "active"
    control.stop("tfi-example-worker")
    assert [command[-1] for command in commands if command[1] == "stop"] == ["tfi-example-worker"]
    assert control.status("tfi-example-worker")["pid"] == 0


def test_macos_stop_waits_for_launchd_process_exit(tmp_path, monkeypatch):
    from management_common import portal_service_control as module
    states = iter(["state = running\n pid = 44\n", "state = exiting\n pid = 44\n", ""])
    sleeps = []
    monkeypatch.setattr(module.time, "sleep", sleeps.append)
    def run(*args, check=True):
        if args[1] == "print":
            output = next(states)
            return subprocess.CompletedProcess(args, 0 if output else 113, output, "")
        assert args[1] == "bootout"
        return subprocess.CompletedProcess(args, 0, "", "")
    ServiceControl(platform="darwin", runner=run, agent_root=tmp_path, uid=501).stop("fixture.service")
    assert sleeps == [0.2]


def test_service_stop_timeout_never_claims_a_live_pid_has_exited(monkeypatch):
    control = ServiceControl(platform="darwin", uid=501)
    monkeypatch.setattr(control, "status", lambda _: {"active": "inactive", "pid": 44})
    with pytest.raises(TimeoutError, match="macos service did not stop"):
        control._wait_stopped("fixture.service", timeout=0)


@pytest.mark.parametrize("mode", ["stop", "restart", "child still running"])
def test_macos_codex_drains_native_child_before_unloading(tmp_path, monkeypatch, mode):
    service = "tfi-fixture-codex-app-server@codex_one.service"
    label = ServiceControl.label(service)
    (tmp_path / f"{label}.plist").touch()
    child = SimpleNamespace(pid=45, create_time=lambda: 1001.0)
    events = []
    registered = True

    def run(*args, check=True):
        nonlocal registered
        operation = args[1]
        if operation == "print":
            return subprocess.CompletedProcess(args, 0 if registered else 113,
                                               "state = running\n pid = 44\n" if registered else "", "")
        events.append(operation)
        if operation == "bootout":
            registered = False
        return subprocess.CompletedProcess(args, 0, "", "")

    def terminate():
        events.append("terminate host")
        # The launcher may exit before the native process finishes draining.
        raise psutil.NoSuchProcess(44)

    host = SimpleNamespace(pid=44, children=lambda *, recursive: [child], terminate=terminate,
                           create_time=lambda: 1000.0)
    monkeypatch.setattr(psutil, "Process", lambda pid: {44: host}[pid])

    def wait_procs(processes, *, timeout):
        assert processes == [host, child]
        assert timeout > 0
        events.append("wait for native child")
        return ([host], [child]) if mode == "child still running" else (processes, [])

    monkeypatch.setattr(psutil, "wait_procs", wait_procs)
    settings = dict(platform="darwin", runner=run, agent_root=tmp_path, uid=501,
                    shutdown_state=tmp_path / "state")
    control = ServiceControl(**settings)
    expected = ["terminate host", "wait for native child"]
    if mode == "child still running":
        with pytest.raises(TimeoutError, match="did not drain.*45"):
            control.restart(service)
    else:
        getattr(control, mode)(service)
        expected.append("bootout")
        if mode == "restart":
            expected.append("bootstrap")
    assert events == expected
    if mode == "child still running":
        # The update controller and launcher can both exit while the Codex
        # child still holds its session lock. A retry must still see the child.
        registered = False
        recycled_pid = SimpleNamespace(pid=44, create_time=lambda: 2000.0)
        monkeypatch.setattr(psutil, "Process", lambda pid: {44: recycled_pid, 45: child}[pid])

        def still_running(processes, *, timeout):
            assert processes == [child]
            return [], processes

        monkeypatch.setattr(psutil, "wait_procs", still_running)
        with pytest.raises(TimeoutError, match="did not drain.*45"):
            ServiceControl(**settings).start(service)
        assert events == expected

        monkeypatch.setattr(psutil, "wait_procs", lambda processes, *, timeout: (processes, []))
        ServiceControl(**settings).start(service)
        assert events == [*expected, "bootstrap"]
    assert not list(settings["shutdown_state"].glob("*.shutdown.json"))


def test_portal_services_exposes_health_for_each_deployment():
    args = portal_services._parser().parse_args(["health", "--deployment", "release"])
    assert args.command == "health"
    assert args.deployment == "release"


@pytest.mark.parametrize('platform,expected', [
    ('linux', ('systemctl', '--user', 'kill', '--kill-whom=main', '--signal=HUP', 'worker.service')),
    ('macos', ('launchctl', 'kill', 'SIGHUP', 'gui/501/com.tfi.portal.worker')),
])
def test_handoff_signal_targets_only_the_manager(platform, expected):
    commands = []
    control = ServiceControl(platform=platform, uid=501,
                             runner=lambda *args, **kw: commands.append(args))
    control.signal('worker.service', 'HUP')
    assert commands == [expected]
    with pytest.raises(ValueError):
        control.signal('worker.service', 'TERM')
    assert commands == [expected]


@pytest.mark.parametrize('platform', ['linux', 'macos'])
def test_persisting_enabled_policy_does_not_start_unselected_services(platform):
    commands = []
    control = ServiceControl(platform=platform, uid=501,
                             runner=lambda *args, **kw: commands.append(args))
    control.set_enabled('web.service', True, converge=False)
    assert len(commands) == 1
    assert 'enable' in commands[0]
    assert '--now' not in commands[0]


@pytest.mark.parametrize('platform', ['macos', 'windows'])
def test_unavailable_tree_proof_refuses_before_any_service_operation(platform):
    commands = []
    control = ServiceControl(platform=platform, runner=lambda *args, **kw: commands.append(args))
    with pytest.raises(RuntimeError, match='process-tree proof is unavailable'):
        control.require_stop_barrier('worker.service')
    assert commands == []


def test_cutover_proof_checks_all_old_writer_processes():
    safe = 'ActiveState=inactive\nMainPID=0\nControlPID=0\nControlGroup='
    response = safe
    def run(*args, **kw):
        return subprocess.CompletedProcess(args, 0, response, '')
    control = ServiceControl(platform='linux', runner=run)
    control.require_stopped('worker.service')
    for response in ('', safe.replace('MainPID=0', 'MainPID=42'),
                     safe.replace('ControlPID=0', 'ControlPID=43'),
                     safe.replace('inactive', 'deactivating'), safe + '/old-tree'):
        with pytest.raises(RuntimeError, match='has not fully exited'):
            control.require_stopped('worker.service')


def test_paired_requests_use_existing_native_control_job_adapter(tmp_path, monkeypatch):
    from scripts import tfi_development_runtime as paired
    from tests.support.development_runtime_test_support import write_pair
    root = write_pair(tmp_path)
    (root / 'runtime').mkdir()
    launched = []
    adapter = SimpleNamespace(launch_control_job=lambda *args: launched.append(args))
    monkeypatch.setattr(paired.instance_services, 'adapter', lambda: adapter)
    monkeypatch.setattr(paired, 'management_env', lambda: {'PATH': '/test/bin'})
    monkeypatch.setattr(paired, 'runtime_python', lambda _: '/test/python')
    from management_common import paired_services
    monkeypatch.setattr(paired_services, 'supervisor_environment', paired.management_env)
    monkeypatch.setattr(paired_services, 'runtime_python', paired.runtime_python)
    restart = paired.request_restart(root, 'dev', ['execution-worker'])
    activation = paired.request_activation(root, ['code/example.py'], 'a' * 40)
    assert restart['queued'] and activation['queued']
    assert len(launched) == 2
    for instance, record, command, env, log in launched:
        assert record['unit'].startswith('tfi-control-')
        assert command[0] == '/test/python'
        assert env == {'PATH': '/test/bin', 'PORTAL_INSTANCE_ROOT': str(root)}
        assert log.parent == root / 'runtime'
    assert launched[0][2][-2:] == ['--component', 'execution-worker']
    assert '--request' in launched[1][2]
    with pytest.raises(ValueError):
        paired.request_restart(root, 'dev', ['postgres'])
    assert len(launched) == 2


def test_linux_control_job_keeps_instance_and_detached_lifetime(tmp_path, monkeypatch):
    from management_common import tfi_release_platform_linux as linux
    from management_common.instance.manifest import load
    from tests.support.instance_test_support import write_instance
    instance = load(write_instance(tmp_path))
    calls = []
    monkeypatch.setattr(linux.subprocess, 'run', lambda *a, **kw: calls.append((a, kw)))
    linux.launch_control_job(instance, {'unit': 'tfi-control-fixture', 'action': 'update-code'},
                             ['python', 'operation.py'], {'PATH': '/bin'}, tmp_path / 'job.log')
    args, options = calls[0]
    assert args[0][:4] == ['systemd-run', '--user', '--collect', '--quiet']
    assert '--property=RuntimeMaxSec=7200' in args[0]
    assert '--setenv=PORTAL_INSTANCE_ROOT=' + str(instance.root) in args[0]
    assert args[0][-2:] == ['python', 'operation.py']
    assert options['check'] is True


def test_windows_control_job_keeps_breakaway_flags(tmp_path, monkeypatch):
    from management_common import tfi_release_platform_windows as windows
    for name, value in [('DETACHED_PROCESS', 8), ('CREATE_NEW_PROCESS_GROUP', 512), ('CREATE_BREAKAWAY_FROM_JOB', 16777216)]:
        monkeypatch.setattr(windows.subprocess, name, value, raising=False)
    calls = []
    def popen(*args, **options):
        calls.append((args, options))
        return SimpleNamespace(pid=123)
    monkeypatch.setattr(windows.subprocess, 'Popen', popen)
    record = {}
    windows.launch_control_job(None, record, ['python', 'job.py'], {'PATH': '/bin'}, tmp_path / 'job.log')
    assert record['pid'] == 123
    assert calls[0][1]['creationflags'] == 8 | 512 | 16777216
    assert calls[0][1]['stdin'] == subprocess.DEVNULL


def test_windows_paired_control_refuses_before_partial_activation(monkeypatch):
    from scripts import tfi_development_runtime as paired
    monkeypatch.setattr(paired.instance_services, 'platform_name', lambda: 'windows')
    calls = []
    monkeypatch.setattr(paired.instance_services, 'controller', lambda _: calls.append('controller'))
    with pytest.raises(RuntimeError, match='unavailable on Windows'):
        paired.control(None)
    assert calls == []
