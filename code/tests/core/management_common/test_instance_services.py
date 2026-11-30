"""Manifest service ownership is checked before any process operation.

:module: platform.core
"""
from pathlib import Path
from types import SimpleNamespace
import json

import pytest

from management_common.instance.manifest import load
from management_common import instance_services as services
from management_common.instance_service_definitions import render
from tests.support.instance_test_support import write_instance


@pytest.fixture
def instance(tmp_path, monkeypatch):
    selected = load(write_instance(tmp_path / 'instance'))
    directory = tmp_path / 'units'
    directory.mkdir()
    for name, content in render(selected, 'linux').items():
        (directory / name).write_text(content)
    from management_common import tfi_release_platform_linux as linux

    def register(directory, units):
        calls.append(('register', tuple(sorted(units))))
        for name, content in units.items():
            (directory / name).write_text(content)
        return []

    def remove(directory, names):
        calls.append(('remove', tuple(names)))
        for name in names:
            (directory / name).unlink()
    native = SimpleNamespace(unit_directory=lambda: directory,
                             unit_path=lambda directory, name: directory / name,
                             manifest_unit_text=linux.manifest_unit_text,
                             register_services=register, remove_services=remove)
    states = {selected.service_name(c) + '.service': 'inactive' for c in selected.document['services']['components']}
    calls = []
    class Controller:
        def status(self, name):
            return {'load': 'loaded', 'active': states[name], 'pid': 1 if states[name] == 'active' else 0}
        def run(self, *arguments, **options):
            name = arguments[3]
            return SimpleNamespace(stdout=f'FragmentPath={directory / name}\nDropInPaths=\n')
        def start(self, name):
            calls.append(('start', name))
            states[name] = 'active'
        def stop(self, name):
            calls.append(('stop', name))
            states[name] = 'inactive'
    monkeypatch.setattr(services, 'platform_name', lambda: 'linux')
    monkeypatch.setattr(services, 'adapter', lambda: native)
    monkeypatch.setattr(services, 'controller', lambda instance: Controller())
    monkeypatch.setattr(services, 'wait_database', lambda instance: calls.append(('ready', 'postgres')))
    return selected, directory, states, calls


def test_start_selects_manifest_services_in_dependency_order(instance):
    selected, directory, states, calls = instance
    result = services.lifecycle('start', selected.root)
    assert result['status'] == 'started'
    assert [name for action, name in calls if action == 'start'][:2] == ['tfi-fixture-postgres.service', 'tfi-fixture-nats.service']
    assert set(name for action, name in calls if action == 'start') == set(states)
    assert calls[1] == ('ready', 'postgres')


@pytest.mark.parametrize('platform', ['macos', 'windows'])
@pytest.mark.parametrize('failure', [False, True])
def test_full_stop_closes_detached_agents_after_admission_stops(instance, monkeypatch, platform, failure):
    selected, directory, states, calls = instance
    monkeypatch.setattr(services, 'platform_name', lambda: platform)
    monkeypatch.setattr(services, 'verify_definitions', lambda *a, **kw: directory)
    for component in services.components(selected):
        states[services.unit_name(selected, component)] = 'active'
    def close(instance):
        assert instance.instance_id == selected.instance_id
        assert all(not row['pid'] for row in services.status(instance).values())
        calls.append(('native', 'closed'))
        if failure:
            raise RuntimeError('Native process remains')
    monkeypatch.setattr(services, 'stop_native_agents', close)
    if failure:
        with pytest.raises(RuntimeError, match='Native process remains'):
            services.lifecycle('stop', selected.root)
    else:
        assert services.lifecycle('stop', selected.root)['status'] == 'stopped'
    assert calls[-1] == ('native', 'closed')


@pytest.mark.parametrize('platform', ['macos', 'windows'])
def test_partial_stop_keeps_excluded_services_running(instance, monkeypatch, platform):
    selected, directory, states, calls = instance
    monkeypatch.setattr(services, 'platform_name', lambda: platform)
    monkeypatch.setattr(services, 'verify_definitions', lambda *a, **kw: directory)
    monkeypatch.setattr(services, 'stop_native_agents', lambda _: calls.append(('native', 'closed')))
    for component in services.components(selected):
        states[services.unit_name(selected, component)] = 'active'

    result = services.lifecycle('stop', selected.root, excluded_components=('postgres', 'nats'))

    assert result['skipped'] == ['nats', 'postgres']
    assert {c for c, row in result['services'].items() if row['pid']} == {'postgres', 'nats'}
    assert {unit for action, unit in calls if action == 'stop'} == {
        services.unit_name(selected, c) for c in services.components(selected) if c not in result['skipped']}
    assert calls[-1] == ('native', 'closed')


def test_foreign_root_prevents_all_process_operations(instance):
    selected, directory, states, calls = instance
    path = directory / 'tfi-fixture-worker.service'
    path.write_text(path.read_text().replace(str(selected.root), '/another-instance'))
    with pytest.raises(ValueError, match='another instance'):
        services.lifecycle('start', selected.root)
    assert calls == []


def test_stopping_does_not_require_current_code_dependencies(instance, monkeypatch):
    selected, directory, states, calls = instance
    monkeypatch.setattr(services, 'render', lambda *args: pytest.fail('stop must not resolve new code dependencies'))
    assert services.verify_definitions(selected, exact=False) == directory


def test_linux_foreign_approved_uid_blocks_start(instance, monkeypatch):
    from management_common import linux_service_accounts

    selected, _, _, calls = instance
    current = {'account': 'service', 'uid': 1000, 'gid': 1000, 'origin': 'manual',
               'creation_ref': 'host provisioning', 'owner': 'host owner', 'approval_ref': 'approval/1'}
    monkeypatch.setattr(linux_service_accounts, 'default_record', lambda: current)
    selected.document['services']['linux_accounts'] = {
        'default': {**current, 'uid': 2000}, 'host_units': {},
    }
    (selected.root / 'instance.json').write_text(json.dumps(selected.document))

    with pytest.raises(ValueError, match='approved instance account'):
        services.lifecycle('start', selected.root)
    assert calls == []


def test_stale_definition_is_rejected_before_start_but_remains_stoppable(instance):
    selected, directory, states, calls = instance
    path = directory / 'tfi-fixture-worker.service'
    path.write_text(path.read_text().replace('RestartSec=3', 'RestartSec=7'))
    with pytest.raises(ValueError, match='differs'):
        services.lifecycle('start', selected.root)
    assert calls == []
    assert services.verify_definitions(selected, exact=False) == directory


def test_start_can_leave_release_web_stopped_for_conversion(instance):
    selected, directory, states, calls = instance
    result = services.lifecycle('start', selected.root, excluded_components=('web',))
    assert result['skipped'] == ['web']
    assert states['tfi-fixture-web.service'] == 'inactive'
    assert ('start', 'tfi-fixture-worker.service') in calls


def test_database_readiness_failure_prevents_starting_consumers(instance, monkeypatch):
    selected, directory, states, calls = instance
    def unavailable(instance):
        raise RuntimeError('database unavailable')
    monkeypatch.setattr(services, 'wait_database', unavailable)
    with pytest.raises(RuntimeError, match='database unavailable'):
        services.lifecycle('start', selected.root)
    assert calls == [('start', 'tfi-fixture-postgres.service')]


@pytest.mark.parametrize('platform', ['linux', 'macos', 'windows'])
def test_start_includes_inactive_accounts_without_changing_boot_policy(instance, monkeypatch, platform):
    selected, directory, states, calls = instance
    document = selected.document
    document['services']['components'] += ['codex-app-server@one', 'codex-app-server@two']
    (selected.root / 'instance.json').write_text(json.dumps(document))
    selected = load(selected.root)
    monkeypatch.setattr(services, 'platform_name', lambda: platform)
    monkeypatch.setattr(services, 'verify_definitions', lambda *args, **kwargs: directory)
    for name, content in render(selected, 'linux').items():
        (directory / name).write_text(content)
        states.setdefault(name, 'inactive')
    control = services.controller(selected)
    run = control.run
    def observed(*args, **kwargs):
        assert 'enable' not in args and 'disable' not in args
        return run(*args, **kwargs)
    control.run = observed
    monkeypatch.setattr(services, 'controller', lambda instance: control)
    one = services.unit_name(selected, 'codex-app-server@one')
    states[one] = 'active'
    # Leftover runtime metadata has no authority over the manifest inventory.
    record = selected.root / 'runtime/codex-accounts-to-restart.json'
    record.parent.mkdir(exist_ok=True)
    record.write_text('[]')
    if platform != 'linux':
        services.lifecycle('stop', selected.root)
        services.lifecycle('stop', selected.root)
    calls.clear()
    result = services.lifecycle('start', selected.root)
    assert ('start', one) in calls
    assert ('start', services.unit_name(selected, 'codex-app-server@two')) in calls
    assert not result['skipped']


def test_definitions_are_refreshed_only_for_the_same_instance(instance, monkeypatch):
    selected, directory, states, calls = instance
    worker = directory / 'tfi-fixture-worker.service'
    worker.write_text(worker.read_text().replace('RestartSec=3', 'RestartSec=7'))
    services.refresh_installed_definitions(selected)
    assert services.verify_definitions(selected) == directory
    assert ('register', (worker.name,)) in calls
    previous = list(calls)
    services.refresh_installed_definitions(selected)
    assert calls == previous
    worker.write_text(worker.read_text().replace(str(selected.root), '/another-instance'))
    with pytest.raises(ValueError, match='another instance'):
        services.install_definitions(selected)
    worker.unlink()
    # A loaded unit without this instance's definition belongs elsewhere.
    with pytest.raises(ValueError, match='loaded from elsewhere'):
        services.install_definitions(selected, ('worker',))


def test_definitions_are_removed_only_when_stopped_and_owned(instance):
    selected, directory, states, calls = instance
    states['tfi-fixture-web.service'] = 'active'
    with pytest.raises(RuntimeError, match='Stop the service'):
        services.remove_definitions(selected)
    states['tfi-fixture-web.service'] = 'inactive'
    (directory / 'tfi-fixture-nats.service').unlink()
    removed = services.remove_definitions(selected)
    assert 'tfi-fixture-nats.service' not in removed and 'tfi-fixture-web.service' in removed
    assert not list(directory.iterdir())


def test_incomplete_creation_blocks_start_but_not_stop(instance):
    selected, directory, states, calls = instance
    record = selected.root / services.CREATION_RECORD
    record.parent.mkdir(exist_ok=True)
    record.write_text(json.dumps({'phase': 'database', 'status': 'failed', 'error': 'psql exited 3'}))
    with pytest.raises(ValueError, match='creation has not completed: psql exited 3'):
        services.lifecycle('start', selected.root)
    assert calls == []
    services.lifecycle('start', selected.root, creating=True)
    assert ('start', 'tfi-fixture-web.service') in calls


def test_instance_jobs_are_owned_units(instance):
    selected, directory, states, calls = instance
    assert 'tfi-fixture-provider-activation.service' in services.owned_units(selected)
    with pytest.raises(ValueError):
        services.job_unit(selected, 'arbitrary')


def test_macos_loaded_job_must_come_from_the_instance_plist(instance, monkeypatch):
    selected, directory, states, calls = instance
    monkeypatch.setattr(services, 'platform_name', lambda: 'macos')
    monkeypatch.setattr(services, 'definition_root', lambda text, platform: str(selected.root))
    control = services.controller(selected)
    paths = {}
    control._launch_target = lambda name: 'gui/1/' + name
    control.run = lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=f"\tpath = {paths.get(args[2], directory / args[2].removeprefix('gui/1/'))}\n")
    monkeypatch.setattr(services, 'controller', lambda instance: control)
    assert services.verify_definitions(selected, exact=False) == directory
    paths['gui/1/tfi-fixture-web.service'] = '/Users/other/Library/LaunchAgents/foreign.plist'
    with pytest.raises(ValueError, match='different definition'):
        services.verify_definitions(selected, exact=False)


def test_declared_inventory_preserves_accounts_aliases_external_programs():
    from types import SimpleNamespace
    from management_common.service import components as catalog
    from management_common.instance_service_definitions import components, dependencies, missing_launchers
    names = [*catalog.CORE_COMPONENTS, 'dev-web', 'gateway', 'claude', 'kimi',
             'kimi-account@one', 'codex-app-server@two', 'external-job']
    instance = SimpleNamespace(document={'services': {'components': names}},
                               service_program=lambda name: ['external'] if name == 'external-job' else None)
    assert components(instance) == ('postgres', 'nats', 'resource', 'execution', 'society', 'worker',
                                     'claude', 'kimi', 'dev-web', 'web', 'gateway',
                                     'codex-app-server@two', 'external-job', 'kimi-account@one')
    assert dependencies(instance, 'kimi-account@one') == ('postgres',)
    assert dependencies(instance, 'gateway') == ('web', 'dev-web')
    assert dependencies(instance, 'external-job') == ('postgres', 'nats', 'resource', 'execution', 'society')
    assert dependencies(instance, 'worker') == dependencies(instance, 'external-job')
    assert missing_launchers(instance) == []
    assert catalog.MODULES['claude'] == catalog.MODULES['claude-code']
    assert not catalog.is_builtin('kimi-account@bad.name')
    assert not catalog.is_builtin('codex-app-server')
    assert catalog.RPC_SOCKET_NAMES == {'web-service.sock', 'execution-service.sock', 'resource-service.sock', 'society-service.sock'}
