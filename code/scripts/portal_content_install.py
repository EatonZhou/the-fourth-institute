"""Explicit Tool content installation from a publication or verified engineering bundle.

Never called by a reader or service startup. Run owner code in a fresh interpreter
from the immutable source, so the publisher's imported/dirty Dev modules cannot
supply declarations. The existing Tool owner retains IDs, audit and atomic writes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile


def install_current_tools():
    """Worker entry, executed only inside the selected source snapshot."""
    from management_portal.resources.providers.tool import install_portal_tools, module_definitions

    declarations = module_definitions()
    digest = hashlib.sha256(json.dumps(declarations, sort_keys=True, ensure_ascii=False,
                                      separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    records = install_portal_tools(declarations)
    return {'tools': {key: record['resource_id'] for key, record in records.items()},
            'versions': {key: record['version'] for key, record in records.items()},
            'declarations_sha256': digest}


def _worker(code, instance_root, python):
    # -I discards PYTHONPATH/current-directory imports; insert exactly the pinned
    # source. Keep instance selection explicit, without altering account policy.
    command = ('import sys,json; sys.path.insert(0,sys.argv[1]); '
               'from scripts.portal_content_install import install_current_tools; '
               'print(json.dumps(install_current_tools(),sort_keys=True))')
    result = subprocess.run([str(python), '-I', '-B', '-c', command, str(code)],
                            cwd=code, env={**os.environ, 'PORTAL_INSTANCE_ROOT': str(instance_root)},
                            text=True, capture_output=True, check=True)
    receipt = json.loads(result.stdout)
    if not isinstance(receipt, dict) or not isinstance(receipt.get('tools'), dict):
        raise ValueError('Invalid published content receipt')
    return receipt


def install_published_tools(repo, commit, *, code_directory='code', instance_root, python):
    """Install exactly Release HEAD while the standard publisher holds its lock.

    Repeating the publication retries installation without incrementing unchanged
    Tool versions. Reject historical commits so an old retry cannot undo a newer
    publication's declarations.
    """
    repo = Path(repo)
    relative = PurePosixPath(code_directory)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('Invalid publication code directory')
    if not re.fullmatch(r'[0-9a-f]{40}', str(commit)):
        raise ValueError('A full publication commit is required')
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True,
                          text=True, check=True).stdout.strip()
    if head != commit:
        raise ValueError('Content source is not current Release HEAD')
    with tempfile.TemporaryDirectory(prefix='tfi-published-content-') as directory:
        root = Path(directory)
        archive = root / 'source.tar'
        with archive.open('wb') as stream:
            subprocess.run(['git', 'archive', commit, '--', code_directory], cwd=repo,
                           stdout=stream, check=True)
        with tarfile.open(archive) as source:
            source.extractall(root, filter='data')
        receipt = _worker(root / code_directory, instance_root, python)
    return {**receipt, 'source': {'kind': 'publication', 'commit': commit}}


def install_engineering_tools(engineering, instance_root):
    """The public offline installer uses its checksummed engineering source."""
    from scripts.tfi_release_install import validate_engineering, engineering_path

    manifest_path = Path(engineering).resolve(strict=True)
    manifest, bundle = validate_engineering(manifest_path)  # never skip verification
    code = engineering_path(bundle, manifest['code']['path'])
    receipt = _worker(code, instance_root, sys.executable)
    return {**receipt, 'source': {'kind': 'engineering', 'code_sha256': manifest['code']['sha256'],
                                'manifest_sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()}}
