"""Native definitions and Telepus lifecycle, using an isolated launchd model.

:module: operations.runtime
"""
import plistlib
import subprocess

import pytest

from management_common.instance.manifest import load
from management_common.operation.errors import OperationError
from management_portal.features.telepus import telegram_client
from management_portal.features.telepus.runtime import TelepusRuntime, COMPONENTS, WEIXIN_COMPONENTS
from management_common import instance_services, tfi_release_platform_macos as macos
from management_common.portal_service_control import ServiceControl
from tests.support.instance_test_support import write_instance


class Launchd:
    def __init__(self):
        self.jobs = {}
        self.disabled = set()
        self.calls = []
        self.fail = False

    def __call__(self, *args, check=True):
        self.calls.append(args)
        assert args[0] == 'launchctl'
        command, target = args[1:3]
        if self.fail and command == 'bootstrap':
            raise subprocess.CalledProcessError(5, args)
        if command == 'print-disabled':
            return subprocess.CompletedProcess(args, 0, '\n'.join(
                '"' + label + '" => true' for label in self.disabled), '')
        if command == 'print':
            path = self.jobs.get(target)
            return subprocess.CompletedProcess(args, 0 if path else 113,
                f'path = {path}\nstate = running\npid = 123\n' if path else '', '')
        if command == 'enable':
            self.disabled.discard(target.split('/', 2)[2])
        elif command == 'disable':
            self.disabled.add(target.split('/', 2)[2])
        elif command == 'bootstrap':
            from pathlib import Path
            path = Path(args[3])
            content = plistlib.loads(path.read_bytes())
            assert content['Label'] not in self.disabled
            self.jobs[target + '/' + content['Label']] = str(path)
        elif command == 'bootout':
            self.jobs.pop(target, None)
        elif command != 'kickstart':
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, '', '')


@pytest.fixture
def native(tmp_path, monkeypatch):
    root = write_instance(tmp_path / 'instance')
    agent_root = tmp_path / 'custom-launch-agents'
    manager = Launchd()
    control = ServiceControl(platform='macos', runner=manager, agent_root=agent_root, uid=501)
    monkeypatch.setattr(instance_services, 'platform_name', lambda: 'macos')
    monkeypatch.setattr(instance_services, 'adapter', lambda: macos)
    monkeypatch.setattr(macos, 'unit_directory', lambda: agent_root)
    monkeypatch.setattr(macos, 'service_controller', lambda: control)
    # Instance operations build their own launchd controller (agent root and
    # shutdown state come from the instance); route it to the same fake.
    monkeypatch.setattr(instance_services, 'controller', lambda instance: control)
    return TelepusRuntime(root=root), manager, root, agent_root


def test_weixin_registers_exact_instance_services_and_survives_repeated_enable(native):
    runtime, manager, root, directory = native
    assert not runtime.status(WEIXIN_COMPONENTS)['complete']
    assert runtime.ensure_weixin()['complete']
    instance = load(root)
    assert all(c in instance.document['services']['components'] for c in WEIXIN_COMPONENTS)
    assert COMPONENTS[1] not in instance.document['services']['components']
    files = list(directory.glob('*.plist'))
    assert len(files) == 2
    for path in files:
        definition = plistlib.loads(path.read_bytes())
        assert definition['EnvironmentVariables']['PORTAL_INSTANCE_ROOT'] == str(root)
        assert definition['RunAtLoad']
        assert definition['WorkingDirectory'] == str(instance.code_root())
        assert definition['ProgramArguments'][-1] in WEIXIN_COMPONENTS
    first_jobs = dict(manager.jobs)
    runtime.ensure_weixin()
    assert manager.jobs == first_jobs
    assert sum(c[1] == 'bootstrap' for c in manager.calls) == 2


def test_switch_disables_persistent_startup_and_reenables_without_restart(native):
    runtime, manager, root, directory = native
    assert runtime.set_enabled(True)['complete']
    assert not runtime.set_enabled(False)['enabled']
    assert len(manager.disabled) == 3 and not manager.jobs
    assert len(list(directory.glob('*.plist'))) == 3
    assert runtime.set_enabled(True)['complete']
    assert not manager.disabled


def test_failure_retains_registration_for_retry_and_does_not_report_ready(native):
    runtime, manager, root, directory = native
    manager.fail = True
    with pytest.raises(OperationError):
        runtime.ensure_weixin()
    assert not runtime.status(WEIXIN_COMPONENTS)['complete']
    manager.fail = False
    assert runtime.ensure_weixin()['complete']


def test_other_instance_definition_is_never_overwritten(native):
    runtime, manager, root, directory = native
    directory.mkdir()
    instance = load(root)
    path = macos.unit_path(directory, instance.service_prefix + '-' + WEIXIN_COMPONENTS[0] + '.service')
    original = plistlib.dumps({'EnvironmentVariables': {'PORTAL_INSTANCE_ROOT': '/another-instance'}})
    path.write_bytes(original)
    with pytest.raises(OperationError, match='another instance'):
        runtime.ensure_weixin()
    assert path.read_bytes() == original and not manager.jobs


def test_linux_persistent_switch_contract():
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, 'enabled\n', '')
    control = ServiceControl(platform='linux', runner=run)
    name = 'tfi-fixture-telepus-weixin-router.service'
    control.set_enabled(name, True)
    assert control.is_enabled(name)
    control.set_enabled(name, False)
    assert calls == [('systemctl', '--user', 'enable', '--now', name),
                     ('systemctl', '--user', 'is-enabled', name),
                     ('systemctl', '--user', 'disable', '--now', name)]


def test_unsupported_host_reports_unavailable_without_registration(native, monkeypatch):
    runtime, manager, root, directory = native
    monkeypatch.setattr(instance_services, 'platform_name', lambda: 'windows')
    assert not runtime.status()['available']
    with pytest.raises(OperationError):
        runtime.ensure_weixin()
    assert not directory.exists() and not manager.calls


def test_channel_management(native, monkeypatch):
    from management_portal.features.telepus import configuration, setup
    from unittest.mock import Mock
    import json
    runtime, manager, root, directory = native
    bot = Mock()
    monkeypatch.setattr(telegram_client, 'TelegramClient', lambda *a, **k: bot)
    bot.get_webhook_info.return_value = {'result': {'url': ''}}
    def act(action, **fields):
        return setup.manage(load(root), dict(action=action, **fields), 'admin')
    def save(number, **fields):
        bot.get_me.return_value = {'result': dict(id=number, username='local_bot', is_bot=True)}
        return act('save', token=str(number) + ':' + 'x' * 34, **fields)
    assert not act('status')['credential']
    assert not act('enable', channel='weixin')['credential']
    view = save(12345)
    assert 'x' * 34 not in json.dumps(view)
    assert not view['services']['units'][1]['active']
    assert act('enable', channel='telegram')['services']['complete']
    assert act('disable', channel='weixin')['services']['units'][0]['active']
    with pytest.raises(OperationError):
        runtime.ensure_weixin()
    assert not act('disable', channel='telegram')['services']['enabled']
    before = configuration.snapshot(load(root))
    bot.get_webhook_info.return_value = {'result': {'url': 'occupied'}}
    with pytest.raises(configuration.SetupError, match='Webhook'):
        save(67890)
    bot.get_webhook_info.return_value = {'result': {'url': ''}}
    assert save(67890)['confirm']['bot_id'] == 67890
    assert configuration.snapshot(load(root)) == before
    assert save(67890, replace=67890)['identity']['bot_id'] == 67890
    assert configuration.snapshot(load(root))['prefix'] == 'tg:67890:'
    bot.get_updates.assert_not_called()
    bot.call.assert_not_called()


def test_windows_user_service_lifecycle(tmp_path, monkeypatch):
    from management_common import instance_service_definitions as definitions
    from management_common.tfi_windows_user_services import WindowsServiceControl
    root = write_instance(tmp_path / 'user')
    monkeypatch.setattr(instance_services, 'platform_name', lambda: 'windows')
    monkeypatch.setattr(definitions, 'platform_name', lambda: 'windows')
    control = WindowsServiceControl(instance_services.definition_directory(load(root)))
    active = set()
    def status(name):
        assert control.definition(name)['mode'] == 'user'
        return {'load': 'loaded', 'active': 'active' if name in active else 'inactive'}
    monkeypatch.setattr(control, 'start', active.add)
    monkeypatch.setattr(control, 'stop', active.discard)
    monkeypatch.setattr(control, 'status', status)
    monkeypatch.setattr(instance_services, 'controller', lambda _: control)
    runtime = TelepusRuntime(root=root)
    assert runtime.ensure_weixin()['complete'] and len(active) == 2
    assert runtime.ensure_weixin()['complete'] and len(active) == 2
    assert not runtime.set_enabled(False)['enabled'] and not active


def test_exclusive_receiver_and_scoped_chat(tmp_path, monkeypatch):
    from tests.support.instance_test_support import select_instance
    from management_portal.features.telepus import configuration as config
    instance = select_instance(monkeypatch, tmp_path / 'local')
    with config.receiver():
        with pytest.raises(config.SetupError):
            with config.receiver():
                pytest.fail('second poller started')
    with config.receiver():
        assert config.private_chat(9922) == '9922'
    config.save(instance, dict(prefix='tg:42:'))
    assert not config.current_chat('9922')
    assert config.remote_chat(config.private_chat(9922)) == '9922'
    with pytest.raises(config.SetupError):
        config.remote_chat('tg:73:9922')


def test_rejected_identity_and_unreachable_group(native, monkeypatch):
    from management_portal.features.telepus import configuration, setup, group_setup
    from unittest.mock import Mock
    runtime, manager, root, directory = native
    bot = Mock()
    monkeypatch.setattr(telegram_client, 'TelegramClient', lambda *a, **k: bot)
    monkeypatch.setattr(group_setup, 'TelegramClient', lambda *a, **k: bot)
    secret = '123456:' + 'q' * 32
    instance = load(root)
    for error in (TimeoutError(secret), RuntimeError('HTTP 401 ' + secret)):
        bot.get_me.side_effect = error
        with pytest.raises(configuration.SetupError) as exc:
            setup.manage(instance, dict(action='save', token=secret), 'admin')
        assert secret not in str(exc.value) and configuration.snapshot(instance) == {}
    bot.get_me.side_effect = None
    bot.get_me.return_value = {'result': dict(id=123456, username='local_bot', is_bot=True)}
    bot.get_webhook_info.return_value = {'result': {'url': ''}}
    setup.manage(instance, dict(action='save', token=secret), 'admin')
    original = configuration.snapshot(instance)
    bot.call.side_effect = [TimeoutError(secret), {'result': dict(id=-123, type='group')},
                            {'result': dict(status='left')}]
    for _ in range(2):
        with pytest.raises(configuration.SetupError) as exc:
            setup.manage(instance, dict(action='check_group', chat=-123), 'admin')
        assert secret not in str(exc.value) and original == configuration.snapshot(instance)
