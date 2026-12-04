"""Commit selected Dev working files through the ordinary Git index and branch."""
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
import subprocess


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.PIPE)


def stage_paths(root: Path, requested: tuple[str, ...], *, all_files=False) -> None:
    # A detached Dev HEAD cannot record the publication on the development branch.
    git(root, 'symbolic-ref', '--quiet', 'HEAD')
    if all_files:
        git(root, 'add', '-A')
    else:
        if not requested:
            raise ValueError('Select --path (repeatable), or --all')
        available = set(git(root, 'ls-files', '-z', '--cached', '--others',
                            '--exclude-standard').decode().split('\0')) - {''}
        # A retry can name the old side of a deletion or rename already in the index.
        deleted = set(git(root, 'diff', '--cached', '--no-renames', '--diff-filter=D',
                          '--name-only', '-z').decode().split('\0')) - {''}
        selectable = available | deleted
        selected = set()
        for name in requested:
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or (path.parts and path.parts[0] == '.git'):
                raise ValueError(f'Expected a repository-relative path: {name}')
            name = str(path)
            matches = {item for item in selectable
                       if name == '.' or item == name or item.startswith(name + '/')}
            if not matches:
                raise ValueError(f'No tracked or non-ignored source path: {name}')
            selected.update(matches & available)
        if selected:
            git(root, 'add', '-A', '--', *[':(literal)' + name for name in sorted(selected)])


def commit_staged(root: Path, message: str) -> str:
    # Pre-existing staged work may accompany a publication. Never reset the index
    # or working files: edits after staging remain available for the next commit.
    if git(root, 'diff', '--cached', '--name-only', '-z'):
        git(root, 'commit', '-m', message)
    return git(root, 'rev-parse', 'HEAD').decode().strip()


def prepare_revision(root, artifacts, *, baseline, message, code_directory='code'):
    """Build one reviewed tree. A message commits the index; None reviews HEAD."""
    from scripts.portal_frontend_assets import prepared_snapshot
    from scripts.portal_seed_build import has_source, prepared_seed
    from scripts.portal_seed_inventory import refresh_staged_inventory, verify_publication_inventory

    staging = message is not None
    tree = (git(root, 'write-tree') if staging else git(root, 'rev-parse', 'HEAD^{tree}')).decode().strip()
    if not has_source(root, tree):
        # Old repositories track the generated inventory itself.
        if staging and refresh_staged_inventory(root, baseline):
            tree = git(root, 'write-tree').decode().strip()
        verify_publication_inventory(root, tree, baseline)
    snapshot = artifacts.enter_context(prepared_snapshot(root, tree, code_directory))
    seed = artifacts.enter_context(prepared_seed(root, tree))
    source = commit_staged(root, message) if staging else git(root, 'rev-parse', 'HEAD').decode().strip()
    if git(root, 'rev-parse', source + '^{tree}').decode().strip() != tree:
        raise RuntimeError('Publication inputs changed during the build; retry from the new tree')
    return source, snapshot, seed


def commit(root: Path, requested: tuple[str, ...], message: str, *, all_files=False, baseline='HEAD') -> str:
    """Stage the requested paths and commit the reviewed index, without publishing."""
    stage_paths(root, requested, all_files=all_files)
    with ExitStack() as artifacts:
        source, _, _ = prepare_revision(root, artifacts, baseline=baseline, message=message)
        return source
