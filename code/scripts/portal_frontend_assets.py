"""Build the publication's Git snapshot, without staging its generated files."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import tarfile
import tempfile

from management_common.frontend_assets import prepare


@contextmanager
def prepared_snapshot(repo, reference, code_directory='code'):
    with tempfile.TemporaryDirectory(prefix='tfi-frontend-') as directory:
        root = Path(directory)
        archive = root / 'source.tar'
        with archive.open('wb') as stream:
            subprocess.run(['git', 'archive', reference, '--', code_directory], cwd=repo,
                           stdout=stream, check=True)
        with tarfile.open(archive) as source:
            source.extractall(root, filter='data')
        code = root / code_directory
        before = {p.relative_to(code) for p in code.rglob('*') if p.is_file()}
        declared = prepare(code)
        # Classic bridges can still be tracked. Promote the build owner's
        # declared outputs, plus newly materialized files from older snapshots.
        # All bytes come from this Git snapshot, never the dirty working tree.
        generated = sorted(set(declared) | {
            p.relative_to(code) for p in code.rglob('*')
            if p.is_file() and p.relative_to(code) not in before})
        yield code, generated


def install_generated(snapshot, destination):
    code, generated = snapshot
    for relative in generated:
        target = Path(destination) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(code / relative, temporary)
            temporary.chmod(0o644)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
