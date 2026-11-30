"""Web and backend launchers select one complete source tree before imports.

:design: decision_08bb2d9141f9
:module: platform.core
"""
import json
import os
import plistlib
import subprocess
import sys

import pytest

from management_common.instance.manifest import load
from management_common import tfi_release_platform_linux, tfi_release_platform_macos, tfi_release_platform_windows
from tests.support.instance_test_support import write_instance


@pytest.fixture
def installation(tmp_path):
    release = tmp_path / 'code' / 'release checkout'
    shared = tmp_path / 'code' / 'shared source'
    for root, marker in ((release, 'old release'), (shared, 'shared')):
        for package in ('management_common', 'management_common/service', 'management_portal/execution',
                        'management_portal/permission_system'):
            (root / package).mkdir(parents=True, exist_ok=True)
            (root / package / '__init__.py').write_text('')
        # Resolve a Common dependency during package import, before any of
        # Portal's entry modules can be imported. Each tree supplies its own.
        (root / 'management_portal/__init__.py').write_text(
            'from management_common.service.endpoint import owner as bootstrap_owner\n'
        )
        for module in ('management_common/service/endpoint.py', 'management_portal/web_only.py',
                       'management_portal/execution/service.py', 'management_portal/permission_system/check.py'):
            (root / module).write_text(f'owner = {marker!r}\n')
    instance = load(write_instance(tmp_path / 'instance', code=release, dev=True, dev_code=shared))
    environment = dict(os.environ, PORTAL_INSTANCE_ROOT=str(instance.root))
    environment.pop('PYTHONPATH', None)
    return instance, release, shared, environment


PROBE = "\nfrom management_portal import bootstrap_owner\nimport management_portal.web_only as web\nimport management_portal.execution.service as service\nimport management_common.service.endpoint as common\nimport management_portal.permission_system.check as permission\nimport json, os\nprint(json.dumps([web.owner, service.owner, common.owner, permission.owner, bootstrap_owner,\n                  os.environ.get('PORTAL_DEPLOYMENT')]))\n"


@pytest.mark.parametrize('component', ['web', 'dev-web', 'society', 'execution', 'resource'])
def test_shared_contracts_are_selected_before_bootstrap_dependencies(installation, component):
    instance, _, shared, environment = installation
    code = instance.service_code(component)
    environment.update(instance.service_environment(component))
    result = subprocess.run([sys.executable, '-B', '-c', PROBE], cwd=code,
                            env=environment, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    deployment = {'web': 'release', 'dev-web': 'dev'}.get(component)
    assert code == shared
    assert json.loads(result.stdout) == ['shared'] * 5 + [deployment]


def test_missing_shared_owner_does_not_fall_back_to_release(installation):
    instance, release, shared, environment = installation
    (shared / 'management_portal').rename(shared / 'unavailable')
    result = subprocess.run([sys.executable, '-B', '-c', PROBE], cwd=instance.service_code('web'),
                            env=environment, text=True, capture_output=True, timeout=15)
    assert result.returncode != 0
    assert 'ModuleNotFoundError' in result.stderr
    assert (release / 'management_portal/web_only.py').is_file()


def test_instance_without_a_dev_deployment_runs_its_release_code(installation, tmp_path):
    _, release, _, environment = installation
    instance = load(write_instance(tmp_path / 'single', code=release))
    environment.update(instance.service_environment('web'))
    result = subprocess.run([sys.executable, '-B', '-c', PROBE], cwd=instance.service_code('web'),
                            env=environment, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ['old release'] * 5 + ['release']


def test_native_definitions_use_shared_code_with_distinct_web_identity(installation):
    instance, release, shared, _ = installation
    from management_common.code_environment import environment_directory
    for root in (release, shared):
        (root / 'scripts').mkdir()
        (root / 'scripts/bootstrap_portal').write_text('# dependency fixture\n')
        interpreter = environment_directory(root) / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        interpreter.parent.mkdir(parents=True, exist_ok=True)
        if not interpreter.exists():
            interpreter.symlink_to(sys.executable)
    for component, deployment in [('web', 'release'), ('dev-web', 'dev')]:
        linux = tfi_release_platform_linux.manifest_unit_text(instance, component)
        assert f'WorkingDirectory={shared}' in linux
        assert f'PORTAL_DEPLOYMENT={deployment}' in linux
        macos = plistlib.loads(tfi_release_platform_macos.manifest_unit_text(instance, component).encode())
        assert macos['WorkingDirectory'] == str(shared)
        assert macos['EnvironmentVariables']['PORTAL_DEPLOYMENT'] == deployment
        windows = json.loads(tfi_release_platform_windows.manifest_unit_text(instance, component))
        assert windows['code'] == str(shared)
        assert windows['environment']['PORTAL_DEPLOYMENT'] == deployment
        assert instance.deployments[deployment]['code_root'] == str(release if deployment == 'release' else shared)
