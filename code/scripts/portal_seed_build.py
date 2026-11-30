"""Validate/build the selected Git tree's public seed before Release advances."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

SOURCE = 'instance/example_instance/source'
OUTPUT = 'instance/example_instance/seed'


def has_source(repo, reference):
    return bool(subprocess.check_output(
        ['git', 'ls-tree', reference, '--', SOURCE + '/fixture.json'], cwd=repo))


@contextmanager
def prepared_seed(repo, reference):
    if not has_source(repo, reference):
        yield None
        return
    tracked = subprocess.check_output(['git', 'ls-tree', '-r', reference, '--', OUTPUT], cwd=repo)
    if tracked:
        raise ValueError('Generated public seed must not be committed alongside source fixtures')
    with tempfile.TemporaryDirectory(prefix='tfi-seed-') as temporary:
        root = Path(temporary)
        with tempfile.TemporaryFile() as archive:
            subprocess.run(['git', 'archive', reference, '--', 'code', SOURCE], cwd=repo,
                           stdout=archive, check=True)
            archive.seek(0)
            with tarfile.open(fileobj=archive) as contents:
                if any(not (member.isfile() or member.isdir()) for member in contents.getmembers()):
                    raise ValueError('Seed snapshot must contain regular source files')
                contents.extractall(root, filter='data')
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith(('PORTAL_', 'TFI_', 'PYTHONPATH'))}
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        result = root / OUTPUT
        subprocess.run([sys.executable, '-m', 'management_common.instance_seed', str(root), str(result)],
                       cwd=root / 'code', env=environment, check=True)
        yield result


def install_generated(seed, repo):
    if seed is None:
        return
    target = Path(repo) / OUTPUT
    if target.is_symlink() or any(p.is_symlink() for p in target.parents):
        raise ValueError('Seed output cannot be a symlink')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.seed-install-', dir=target.parent) as temporary:
        tree = Path(temporary) / 'seed'
        shutil.copytree(seed, tree)
        previous = Path(temporary) / 'previous'
        if target.exists():
            target.rename(previous)
        try:
            tree.rename(target)
        except BaseException:
            if previous.exists():
                previous.rename(target)
            raise
