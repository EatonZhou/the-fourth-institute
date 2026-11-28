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


def _scan(roots, errors):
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
            except FileNotFoundError as exc:
                if directory == root:
                    _record_error(errors, directory, exc)
            except OSError as exc:
                _record_error(errors, directory, exc)


def workspace_usage(root):
    """Return logical bytes for regular files with one link, plus HDD declarations."""
    root = Path(root)
    errors = []
    size = sum(info.st_size for _, _, info in _scan([root], errors)
               if stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    index = root / 'HDD' / 'INDEX.md'
    dependencies = []
    try:
        if _directory(root.lstat()) and _directory(index.parent.lstat()) and stat.S_ISREG(index.lstat().st_mode):
            rows = index.read_text(encoding='utf-8').splitlines()
            for position, row in enumerate(rows):
                fields = row.strip().strip('|').split('|')
                if len(fields) < 2 or not all(field.strip().strip(':').strip('-') == '' for field in fields):
                    continue
                for item in rows[position + 1:]:
                    if '|' not in item:
                        break
                    dependencies.append(item.strip())
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as exc:
        _record_error(errors, index, exc)
    return {'bytes': size, 'errors': errors, 'hdd_dependencies': dependencies}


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
    from management_common.instance_manifest import load, AREAS
    instance = load()
    return shared_usage([instance.area(area) for area in AREAS])
