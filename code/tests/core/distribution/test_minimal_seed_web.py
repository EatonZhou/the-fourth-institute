"""First administrator and minimum entrypoints over real HTTP.

:module: operations.deployment

:feature: workbench
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest


@pytest.mark.parametrize('examples', ['exclude', 'include'])
def test_new_instance_first_login_and_entrypoints(examples):
    run_web_scenario(examples)


def test_new_instance_browser_configuration():
    run_web_scenario('browser')


def run_web_scenario(examples):
    # A short private path is needed for local RPC/PG Unix sockets. The fixture
    # owns its cluster rather than using pytest's schema-isolated shared cluster.
    with tempfile.TemporaryDirectory(prefix='seed-web-', dir='/tmp') as temporary:
        root = Path(temporary)
        (root / 'tmp').mkdir()
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith(('PORTAL_', 'TFI_', 'PG'))}
        environment.update({k: v for k, v in os.environ.items() if k.startswith('PORTAL_TEST_POSTGRES_')})
        environment.update(TMPDIR=str(root / 'tmp'), PYTHONDONTWRITEBYTECODE='1')
        result = subprocess.run([sys.executable, '-m', 'tests.fixtures.minimal_seed_web',
                                 str(root), examples],
                                cwd=Path(__file__).resolve().parents[3], env=environment,
                                capture_output=True, text=True, timeout=240)
        assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-18000:]
        print(result.stdout)


@pytest.mark.parametrize('minimal,registered', [(True, False), (True, True), (False, False), (False, True)])
def test_installation_view_respects_instance_and_existing_entry(tmp_path, monkeypatch, minimal, registered):
    """Owner boundary on isolated PG; the mapping is test state, not an activation receipt."""
    import json
    from tests.support.instance_test_support import write_instance
    from management_portal.distribution.seed_site import entry
    from management_portal.workbench.store import Store
    root = write_instance(tmp_path / 'instance')
    path = root / 'instance.json'
    document = json.loads(path.read_text())
    document['seed_version'] = 'minimal-' + 'a' * 24 if minimal else 'ordinary-installation'
    path.write_text(json.dumps(document))
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(root))
    owner = Store()
    if registered:
        with owner.connect() as connection:
            connection.execute('INSERT INTO native_entrypoints(name,app_id) VALUES(%s,%s)',
                               ('development', 'workbench_aaaaaaaaaaaa'))
    for packaging in (False, True):
        result = entry('fixture-user', packaging=packaging)
        if minimal and not registered:
            assert result == {'schema': 'tfi.installation-view.v1',
                              'view': 'packaging' if packaging else 'development',
                              'module': '/static/minimal_installation.js'}
        else:
            assert result is None
    with owner.connect() as connection:
        rows = connection.execute('SELECT name,app_id FROM native_entrypoints').fetchall()
        assert len(rows) == int(registered)
        if registered:
            assert rows[0]['app_id'] == 'workbench_aaaaaaaaaaaa'
