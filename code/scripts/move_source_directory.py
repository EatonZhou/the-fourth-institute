"""Move a repository-relative source directory in the configured shared Dev.

Run "move OLD NEW", publish both paths, then run "finish OLD NEW".
Finish moves remaining ignored dependencies in each checkout to its own NEW
and removes known ignored caches and empty directories. It can be repeated
after interruption. Use the same --dependency names as for the original move.
Move uses Git's directory rename, carrying ignored node_modules (including
its symlinks) and retaining staged and unstaged source changes. Unknown
untracked files must be saved or accounted for before the move. Repeat the
same move after an interruption. Verify is read-only and exits 1 while the
old location is present in either deployment.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import tfi_dev
else:
    import tfi_dev
from management_common import secure_paths
from management_common.configuration_files import atomic_json


def relative(value):
    path = Path(value)
    if (path.anchor or not path.parts or '..' in path.parts
            or any(part.casefold() == '.git' for part in path.parts)):
        raise ValueError(f'Expected a repository-relative path: {value}')
    return path


def location(root, relative_path):
    path = root
    for part in relative_path.parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'Redirected location: {path}')
    return path


def verify(dev, release, old):
    result = {}
    for name, root in [('dev', dev), ('release', release)]:
        parent = location(root, old.parent)
        try:
            (parent / old.name).lstat()
        except (FileNotFoundError, NotADirectoryError):
            result[name] = False
        else:
            result[name] = True
    return result


def git_files(dev, path):
    data = subprocess.check_output(
        ['git', '--literal-pathspecs', 'ls-files', '--stage', '-z', '--', str(path)], cwd=dev)
    files = set()
    for record in data.split(b'\0'):
        if record:
            info, name = record.split(b'\t', 1)
            mode, _, stage = info.split()
            if mode == b'160000' or stage != b'0':
                raise ValueError(f'Submodule or unresolved index entry: {os.fsdecode(name)}')
            files.add(dev / os.fsdecode(name))
    return files


def cache_file(path, old):
    parts = path.relative_to(old).parts
    if path.parent.name == '__pycache__' and path.suffix in {'.pyc', '.pyo'}:
        return True
    if '.pytest_cache' in parts:
        tail = parts[parts.index('.pytest_cache') + 1:]
        return tail in {('.gitignore',), ('CACHEDIR.TAG',), ('README.md',),
                        ('v', 'cache', 'lastfailed'), ('v', 'cache', 'nodeids'),
                        ('v', 'cache', 'stepwise')}
    return False


def inventory(dev, old, tracked, dependencies):
    candidates = []
    caches = {}
    directories = []

    def visit(directory):
        for path in directory.iterdir():
            if path.name.casefold() == '.git':
                raise ValueError(f'Nested repository: {path}')
            if path in tracked:
                if path.is_dir() and not path.is_symlink():
                    raise ValueError(f'Tracked file replaced by directory: {path}')
                continue
            if path.name in dependencies and path.is_dir():
                candidates.append(path)
            elif path.is_symlink() or path.is_junction():
                raise ValueError(f'Untracked link: {path}')
            elif path.is_dir():
                if path.is_mount():
                    raise ValueError(f'Mounted directory: {path}')
                visit(path)
                directories.append(path)
            elif path.is_file() and cache_file(path, old):
                candidates.append(path)
                caches[path] = path.stat()
            else:
                raise ValueError(f'Untracked content: {path}')

    visit(old)
    require_ignored(dev, [os.fsencode(p.relative_to(dev)) for p in candidates])
    return caches, directories, [p for p in candidates if p not in caches]


def require_ignored(root, names):
    if not names:
        return
    result = subprocess.run(['git', 'check-ignore', '--stdin', '-z'], cwd=root,
                            input=b'\0'.join(names) + b'\0', stdout=subprocess.PIPE)
    if result.returncode not in (0, 1):
        result.check_returncode()
    missing = set(names) - set(result.stdout.split(b'\0'))
    if missing:
        raise ValueError(f'Untracked, not ignored: {os.fsdecode(min(missing))}')


def remove_caches(root, caches):
    for path, original in caches.items():
        with secure_paths.open_directory(root, path.parent.relative_to(root).parts) as parent:
            current = secure_paths.lstat_child(parent, path.name)
            if (not os.path.samestat(original, current) or original.st_size != current.st_size
                    or original.st_mtime_ns != current.st_mtime_ns):
                raise ValueError(f'Cache changed during move: {path}')
            secure_paths.unlink_child(parent, path.name)


def directory_id(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino]


def move(dev, release, old, new, dependencies):
    if old == new or old in new.parents or new in old.parents:
        raise ValueError('Source and destination overlap')
    source, target = location(dev, old), location(dev, new)
    if release.is_relative_to(source) or target.is_relative_to(release) or source.is_relative_to(release):
        raise ValueError('Move overlaps the Release worktree')
    with tfi_dev.lock(dev):
        admin = Path(tfi_dev.git(dev, 'rev-parse', '--absolute-git-dir'))
        journal = admin / 'source-directory-move.json'
        if journal.exists():
            pending = json.loads(journal.read_text(encoding='utf-8'))
            if [str(old), str(new)] != pending['paths']:
                raise ValueError(f'Finish pending move first: {pending["paths"]}')
            if not source.exists() and target.is_dir() and directory_id(target) == pending['directory']:
                indexed_old, indexed_new = git_files(dev, old), git_files(dev, new)
                if indexed_old and not indexed_new:
                    # git mv renamed the directory but did not commit its index lock.
                    target.rename(source)
                elif indexed_new and not indexed_old:
                    journal.unlink()
                    return verify(dev, release, old)
            if not source.is_dir() or directory_id(source) != pending['directory']:
                raise ValueError(f'Move interrupted with changed directory identity; inspect {journal}')

        if not source.is_dir() or os.path.lexists(target) or git_files(dev, new):
            raise ValueError('Expected a source directory and an unused destination')
        parent = next(p for p in target.parents if p.exists())
        for directory in (source, parent):
            if Path(tfi_dev.git(directory, 'rev-parse', '--show-toplevel')).resolve() != dev:
                raise ValueError(f'Outside the Dev repository: {directory}')
        if source.stat().st_dev != parent.stat().st_dev:
            raise ValueError('Directory rename requires the same filesystem')
        tracked = git_files(dev, old)
        if not tracked:
            raise ValueError(f'No tracked source files: {old}')
        caches, directories, _ = inventory(dev, source, tracked, dependencies)
        target.parent.mkdir(parents=True, exist_ok=True)
        tfi_dev.git(dev, 'mv', '-n', '--', str(old), str(new))
        remove_caches(dev, caches)
        for directory in directories:
            if not any(directory.iterdir()):
                directory.rmdir()
        atomic_json(journal, {'paths': [str(old), str(new)], 'directory': directory_id(source)})
        tfi_dev.git(dev, 'mv', '--', str(old), str(new))
        journal.unlink()
        return verify(dev, release, old)


def committed_files(root, path):
    data = subprocess.check_output(
        ['git', '--literal-pathspecs', 'ls-tree', '-rz', '--name-only', 'HEAD', '--', str(path)],
        cwd=root)
    return {root / os.fsdecode(name) for name in data.split(b'\0') if name}


def checkout_cleanup(root, old, new, dependencies):
    if git_files(root, old) or committed_files(root, old):
        raise ValueError(f'Old source still indexed or committed: {root / old}')
    source, target = location(root, old), location(root, new)
    indexed, committed = git_files(root, new), committed_files(root, new)
    if not indexed or not committed or not target.is_dir():
        raise ValueError(f'Expected a published destination: {target}')
    if not source.exists():
        return root, [], {}, []
    for directory in (source, target):
        if directory.is_mount() or Path(tfi_dev.git(directory, 'rev-parse', '--show-toplevel')).resolve() != root:
            raise ValueError(f'Outside checkout: {directory}')
    caches, directories, installed = inventory(root, source, set(), dependencies)
    transfers = []
    for dep in installed:
        dest = target / dep.relative_to(source)
        parent = location(root, dest.parent.relative_to(root))
        ancestor = next(p for p in (parent, *parent.parents) if p.exists())
        if Path(tfi_dev.git(ancestor, 'rev-parse', '--show-toplevel')).resolve() != root:
            raise ValueError(f'Nested destination checkout: {ancestor}')
        if os.path.lexists(dest) or any(
                f == dest or dest in f.parents or f in dest.parents for f in indexed | committed):
            raise FileExistsError(f'Dependency destination occupied: {dest}')
        if dep.is_mount() or dep.lstat().st_dev != ancestor.stat().st_dev:
            raise ValueError(f'Dependency cannot be renamed on the same filesystem: {dep}')
        if dep.is_symlink() and (parent / os.readlink(dep)).resolve() != dep.resolve():
            raise ValueError(f'Relative dependency link would change its target: {dep}')
        transfers.append((dep, dest, dep.lstat()))
    require_ignored(root, [os.fsencode(dest.relative_to(root).as_posix()) + (b'' if dep.is_symlink() else b'/')
                           for dep, dest, _ in transfers])
    return root, transfers, caches, [*directories, source]


def finish(dev, release, old, new, dependencies):
    if old == new or old in new.parents or new in old.parents:
        raise ValueError('Source and destination overlap')
    # Validate both checkouts before changing either. On retry the inventory
    # naturally omits dependencies already renamed and caches already removed.
    with tfi_dev.lock(dev):
        plans = [checkout_cleanup(root, old, new, dependencies) for root in (dev, release)]
        for root, transfers, caches, directories in plans:
            for dep, dest, original in transfers:
                with (secure_paths.open_directory(root, dep.parent.relative_to(root).parts) as src,
                      secure_paths.open_directory(root, dest.parent.relative_to(root).parts, create=True) as dst):
                    if not os.path.samestat(original, secure_paths.lstat_child(src, dep.name)):
                        raise ValueError(f'Dependency changed during move: {dep}')
                    secure_paths.rename_child_no_replace(src, dep.name, dst, dest.name)
            remove_caches(root, caches)
            for directory in directories:
                with secure_paths.open_directory(root, directory.parent.relative_to(root).parts) as parent:
                    secure_paths.rmdir_child(parent, directory.name)
        return verify(dev, release, old)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('move', 'finish'):
        command = commands.add_parser(name)
        command.add_argument('old')
        command.add_argument('new')
        command.add_argument('--dependency', action='append', default=['node_modules'],
                             help='additional ignored dependency directory basename to carry intact')
    commands.add_parser('verify').add_argument('old')
    args = parser.parse_args(argv)
    settings = tfi_dev.configuration()
    dev, release = (Path(settings[k]).resolve() for k in ('dev', 'main'))
    tfi_dev.branch(dev, 'dev')
    tfi_dev.branch(release, 'main')
    old = relative(args.old)
    if args.command != 'verify':
        if any(relative(name).name != name for name in args.dependency):
            raise ValueError('Expected dependency directory basenames')
        operation = move if args.command == 'move' else finish
        exists = operation(dev, release, old, relative(args.new), set(args.dependency))
    else:
        exists = verify(dev, release, old)
    print(json.dumps({'old': str(old), 'old_path_exists': exists}, ensure_ascii=False))
    return int(exists['dev'] or (args.command != 'move' and exists['release']))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
