"""Checksummed synthetic engineering source for explicit Tool installer tests."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest


def write_engineering_bundle(root):
    code = root / 'code'
    shutil.copytree(Path(__file__).resolve().parents[2], code,
                    ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache', 'node_modules', '.git'))
    database = root / 'seed.sql'
    database.write_text('-- synthetic empty import\n')
    inventory = [{'path': p.relative_to(root).as_posix(),
                  'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                 for p in sorted(root.rglob('*')) if p.is_file()]
    code_files = [{**item, 'path': item['path'][5:]} for item in inventory if item['path'].startswith('code/')]
    canonical = json.dumps(code_files, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    manifest = {'files': {}, 'database': {'format': 'postgresql-sql', 'path': 'seed.sql',
                                         'sha256': hashlib.sha256(database.read_bytes()).hexdigest()},
                'code': {'path': 'code', 'sha256': hashlib.sha256(canonical.encode()).hexdigest()},
                'installer': {'entrypoint': 'code/scripts/tfi_release_install.py'},
                'inventory': inventory}
    path = root / 'manifest.json'
    path.write_text(json.dumps(manifest))
    return path


@pytest.fixture
def engineering_tool_bundle(tmp_path):
    return write_engineering_bundle(tmp_path / 'engineering')


@pytest.fixture
def published_content_child_database(monkeypatch):
    # Only the child process configuration is replaced. Archive extraction,
    # isolated interpreter imports, declaration evaluation and PG writes are real.
    import subprocess
    from tests.support.runtime_configuration_support import child_database_environment
    original = subprocess.run
    def run(args, **kwargs):
        if '-c' in args and 'install_owner' in args[args.index('-c') + 1]:
            args = list(args)
            index = args.index('-c') + 1
            args[index] = args[index].replace('from scripts.portal_content_install',
                'from tests.support.runtime_configuration_support import bind_child_database; '
                'bind_child_database(); from scripts.portal_content_install')
            kwargs['env'] = {**kwargs['env'], **{key: value for key, value in child_database_environment().items()
                              if key.startswith('TFI_PYTEST_CHILD_')}}
        return original(args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', run)
