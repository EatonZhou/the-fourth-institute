"""Every Python service supplies its real imports to restart selection.

:module: operations.deployment
:design: decision_08bb2d9141f9
"""
import json
import os
from pathlib import Path
import subprocess

import pytest

from management_common.instance_manifest import load
from management_portal.service_runtime import component_command
from tests.cases.instance_test_support import write_instance


@pytest.mark.parametrize('component', ['web', 'dev-web', 'gateway'])
def test_web_and_gateway_record_imports_from_launch_environment(tmp_path, monkeypatch, component):
    from management_portal import service_runtime
    instance = load(write_instance(tmp_path / 'instance', dev=True))
    monkeypatch.setattr(service_runtime, 'clean_environment', lambda *args, **kwargs: {
        'PATH': os.defpath, 'PORTAL_INSTANCE_ROOT': str(instance.root),
        **instance.service_environment(component),
    })
    command, environment = component_command(instance, component)
    script = '''
import management_portal
import management_portal.http_instance
import scripts.portal_services
from management_common import loaded_modules
from pathlib import Path
import json, os
record = Path(os.environ[loaded_modules.DIRECTORY_ENV]) / (os.environ[loaded_modules.COMPONENT_ENV] + '.' + str(os.getpid()))
print(json.dumps(sorted(record.read_text().splitlines())))
'''
    result = subprocess.run([command[0], '-B', '-c', script], cwd=instance.service_code(component),
                            env=environment, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    names = json.loads(result.stdout)
    assert 'management_portal.http_instance' in names
    assert 'scripts.portal_services' in names
    assert 'management_common.loaded_modules' in names
