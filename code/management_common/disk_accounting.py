"""Count private Workspace files and shared inodes without following links."""
from __future__ import annotations
from collections import defaultdict
import os
from pathlib import Path
import shutil
import stat

SHARED_WARNING_PERCENT = 5


def _record_error(errors, path, exc):
    errors.append({'path': str(path), 'error': str(exc)})


def _directory(info):
    return stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400


def _scan(roots, errors, *, include_links=False):
    visited = set()
    for root in map(Path, roots):
        stack = [root]
        while stack:
            directory = stack.pop()
            try:
                info = directory.lstat()
                identity = info.st_dev, info.st_ino
                if not _directory(info) or identity in visited:
                    continue
                visited.add(identity)
                yield root, directory, info
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        except OSError as exc:
                            _record_error(errors, entry.path, exc)
                            continue
                        if _directory(info):
                            stack.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400:
                            yield root, Path(entry.path), info
                        elif include_links and (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400):
                            yield root, Path(entry.path), info
            except FileNotFoundError as exc:
                if directory == root:
                    _record_error(errors, directory, exc)
            except OSError as exc:
                _record_error(errors, directory, exc)


def _hdd_rows(workspace, errors):
    index = workspace / 'HDD' / 'INDEX.md'
    rows = []
    try:
        if _directory(workspace.lstat()) and _directory(index.parent.lstat()) and stat.S_ISREG(index.lstat().st_mode):
            table = False
            header = []
            target_column = 1
            for line in index.read_text(encoding='utf-8').splitlines():
                line = line.strip()
                if not line.startswith('|'):
                    table = False
                    header = []
                    continue
                fields = [field.strip().strip('`') for field in line.strip('|').split('|')]
                if len(fields) >= 2 and all(field.strip(':').strip('-') == '' for field in fields):
                    table = True
                    target_column = next((i for i, field in enumerate(header)
                                          if i and any(label in field.casefold() for label in ('目标', '路径', 'target', 'path'))), 1)
                elif table and len(fields) > target_column:
                    rows.append((fields[0], fields[target_column], line))
                else:
                    header = fields
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as exc:
        _record_error(errors, index, exc)
    return rows


def _workspace_boundary(path, roots):
    return next((parent for parent in (path, *path.parents) if parent in roots), None)


def _inspect_link(path, workspace, roots, hdd_rows, errors):
    """Return a violation or the matching declaration for a valid HDD entry."""
    try:
        destination = Path(os.readlink(path))
        requested = path.parent / destination
        resolved = requested.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        _record_error(errors, path, exc)
        return {'path': str(path), 'reason': 'unresolvable_link'}, None
    target_workspace = _workspace_boundary(resolved, roots)
    hdd = workspace / 'HDD'
    if path.is_relative_to(hdd) and target_workspace is not None:
        reason = 'hdd_workspace_target'
    elif target_workspace == workspace and not destination.is_absolute():
        return None, None
    elif target_workspace is None:
        if path.parent == hdd:
            for name, address, row in hdd_rows:
                if address.startswith("hdd_") and ":" in address:
                    from .instance.manifest import current_instance
                    try:
                        declared = current_instance().resolve(address)
                    except (ValueError, OSError) as exc:
                        _record_error(errors, path, exc)
                        continue
                else:
                    declared = Path(address)
                if name == path.name and declared.is_absolute() and declared == resolved:
                    return None, row
        reason = 'outside_workspace'
    elif target_workspace != workspace:
        reason = 'cross_workspace'
    else:
        reason = 'absolute_workspace_link'
    return {'path': str(path), 'target': str(resolved), 'reason': reason}, None


def workspace_usage(root, *, workspace_roots=None):
    """Count quota bytes and inspect links using the complete registered Workspace list."""
    root = Path(root)
    roots = {root} if workspace_roots is None else {Path(path) for path in workspace_roots}
    errors, violations, dependencies = [], [], []
    hdd = {}
    size = 0
    for _, path, info in _scan([root], errors, include_links=True):
        if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400:
            if info.st_nlink == 1:
                size += info.st_size
        elif not _directory(info):
            workspace = _workspace_boundary(path.parent, roots)
            if workspace is None:
                continue
            if path.parent == workspace / 'HDD' and workspace not in hdd:
                hdd[workspace] = _hdd_rows(workspace, errors)
            issue, dependency = _inspect_link(path, workspace, roots, hdd.get(workspace, ()), errors)
            if issue:
                violations.append(issue)
            if dependency:
                dependencies.append(dependency)
    return {'bytes': size, 'errors': errors, 'link_violations': violations,
            'hdd_dependencies': sorted(dependencies)}


def shared_usage(roots):
    """Measure regular hard-linked file data once per inode and once per affected directory."""
    errors, seen, devices = [], {}, {}
    distribution = defaultdict(lambda: defaultdict(int))
    for root, path, info in _scan(roots, errors):
        ident = info.st_dev
        if ident not in devices:
            try:
                total = shutil.disk_usage(path if _directory(info) else path.parent).total
            except OSError as exc:
                _record_error(errors, path, exc)
                continue
            devices[ident] = {'device': ident, 'bytes': 0, 'capacity_bytes': total}
        if not stat.S_ISREG(info.st_mode) or info.st_nlink <= 1:
            continue
        identity = ident, info.st_ino
        if identity not in seen:
            seen[identity] = set()
            devices[ident]['bytes'] += info.st_size
        relative = path.parent.relative_to(root)
        label = str(root.joinpath(*relative.parts[:2]))
        if label not in seen[identity]:
            seen[identity].add(label)
            distribution[ident][label] += info.st_size
    for ident, device in devices.items():
        capacity = device['capacity_bytes']
        device['percent'] = device['bytes'] * 100 / capacity if capacity else 0
        device['warning'] = device['percent'] > SHARED_WARNING_PERCENT
        device['directories'] = [{'path': path, 'bytes': size} for path, size in
                                 sorted(distribution[ident].items(), key=lambda item: (-item[1], item[0]))[:20]]
    return {'status': 'unavailable' if errors else 'ok', 'devices': list(devices.values()), 'errors': errors}


def instance_shared_usage():
    from management_common.instance.manifest import load, AREAS
    instance = load()
    return shared_usage([instance.area(area) for area in AREAS])
