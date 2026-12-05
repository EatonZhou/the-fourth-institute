"""First administrator and minimum entrypoints over real HTTP.

:module: operations.deployment

:feature: workbench
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from shutil import copytree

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
        from tests.support.engineering_bundle_test_support import build_bundle
        from scripts.desktop_package import bundle_engineering
        from scripts.tfi_release_install import digest, validate_engineering

        engineering = build_bundle(root, include_examples=examples == 'include')
        archive = root / 'engineering.zip'
        bundle_engineering(engineering, archive)
        unpacked = root / 'bundle'
        with zipfile.ZipFile(archive) as bundle:
            assert bundle.testzip() is None
            bundle.extractall(unpacked)
        manifest_path = unpacked / 'manifest.json'
        manifest, _ = validate_engineering(manifest_path)
        installed = root / 'installed/code'
        copytree(unpacked / manifest['code']['path'], installed)
        dependencies = Path(__file__).resolve().parents[4] / 'dependencies'
        (installed.parent / 'dependencies').symlink_to(dependencies.resolve(strict=True), target_is_directory=True)
        print(f'engineering archive sha256={digest(archive)}', flush=True)
        result = subprocess.run([sys.executable, '-m', 'tests.fixtures.minimal_seed_web',
                                 str(root), examples, str(manifest_path)],
                                cwd=installed, env=environment,
                                capture_output=True, text=True, timeout=240)
        diagnostic = root / "instance/runtime/command-error.log"
        assert result.returncode == 0, (result.stdout[-4000:] + result.stderr[-18000:]
                                        + (diagnostic.read_text()[-8000:] if diagnostic.is_file() else ""))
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
            connection.execute("""INSERT INTO apps(id,actor,builtin,revision,created_at,updated_at,navigation,native_entrypoint)
                VALUES (%s,'fixture','fixture',1,now(),now(),'','development')""", ('workbench_aaaaaaaaaaaa',))
    for packaging in (False, True):
        result = entry('fixture-user', packaging=packaging)
        if minimal and not registered:
            assert result == {'schema': 'tfi.installation-view.v1',
                              'view': 'packaging' if packaging else 'development',
                              'module': '/static/minimal_installation.js'}
        else:
            assert result is None
    with owner.connect() as connection:
        rows = connection.execute('SELECT native_entrypoint,id AS app_id FROM apps WHERE native_entrypoint IS NOT NULL').fetchall()
        assert len(rows) == int(registered)
        if registered:
            assert rows[0]['app_id'] == 'workbench_aaaaaaaaaaaa'
