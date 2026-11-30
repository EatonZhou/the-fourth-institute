"""Explicit owner content installation from a publication or verified engineering bundle.

Never called by a reader or service startup. Run owner code in a fresh interpreter
from the immutable source, so the publisher's imported/dirty Dev modules cannot
supply declarations. Each owner retains its own identity, audit and atomic writes.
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


def install_owner(owner):
    """Fixed owner dispatch, called only in the verified source interpreter."""
    if owner == 'tools':
        return install_current_tools()
    if owner == 'permission':
        from management_portal.permission_system import install_storage, install_published_builtins
        from management_portal.permission_system.scheme.repository import builtin_documents
        install_storage()
        return install_published_builtins(builtin_documents())
    if owner == 'templates':
        from management_portal.society_service.templates import builtins, migrations, persistence, store
        persistence.database().install()
        migration = migrations.migrate_port_components()
        return {
            'template_migration': migration,
            'templates': store.install_builtins(builtins.definitions()),
        }
    raise ValueError('Unknown published content owner')


class ContentInstallationError(RuntimeError):
    def __init__(self, report):
        super().__init__('Published content installation failed: ' + report['failed_owner'])
        self.content_report = report


def _install_owners(code, instance_root, python, owners, source):
    report = {'source': source, 'owners': {}, 'status': 'installing'}
    for owner in owners:
        try:
            report['owners'][owner] = _worker(code, instance_root, python, owner=owner)
        except Exception as error:
            report.update(status='failed', failed_owner=owner, error_type=type(error).__name__)
            raise ContentInstallationError(report) from error
    return {**report, 'status': 'installed'}


def _worker(code, instance_root, python, *, owner='tools'):
    # -I discards PYTHONPATH/current-directory imports; insert exactly the pinned
    # source. Keep instance selection explicit, without altering account policy.
    command = ('import sys,json; sys.path.insert(0,sys.argv[1]); '
               'from scripts.portal_content_install import install_owner; '
               'print(json.dumps(install_owner(sys.argv[2]),sort_keys=True))')
    result = subprocess.run([str(python), '-I', '-B', '-c', command, str(code), owner],
                            cwd=code, env={**os.environ, 'PORTAL_INSTANCE_ROOT': str(instance_root)},
                            text=True, capture_output=True, check=True)
    receipt = json.loads(result.stdout)
    if not isinstance(receipt, dict):
        raise ValueError('Invalid published content receipt')
    return receipt


def _install_publication(repo, commit, *, code_directory='code', instance_root, python, owners):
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
        return _install_owners(root / code_directory, instance_root, python, owners,
                               {'kind': 'publication', 'commit': commit})


def _install_engineering(engineering, instance_root, *, owners, prepare_target=None):
    """The public offline installer uses its checksummed engineering source."""
    from scripts.tfi_release_install import validate_engineering, engineering_path

    manifest_path = Path(engineering).resolve(strict=True)
    manifest, bundle = validate_engineering(manifest_path)  # never skip verification
    code = engineering_path(bundle, manifest['code']['path'])
    source = {'kind': 'engineering', 'code_sha256': manifest['code']['sha256'],
              'manifest_sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest()}
    if prepare_target is not None:
        prepare_target(manifest)
    return _install_owners(code, instance_root, sys.executable, owners, source)


OWNERS = ('permission', 'tools', 'templates')


def install_published_content(repo, commit, **options):
    return _install_publication(repo, commit, owners=OWNERS, **options)


def install_engineering_content(engineering, instance_root, *, prepare_target=None):
    """Install from verified code, after any offline target preparation commits."""
    return _install_engineering(engineering, instance_root, owners=OWNERS, prepare_target=prepare_target)


def install_published_tools(repo, commit, **options):
    report = _install_publication(repo, commit, owners=('tools',), **options)
    return {**report['owners']['tools'], 'source': report['source']}


def install_engineering_tools(engineering, instance_root):
    report = _install_engineering(engineering, instance_root, owners=('tools',))
    return {**report['owners']['tools'], 'source': report['source']}
