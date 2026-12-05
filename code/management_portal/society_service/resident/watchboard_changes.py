"""Observe status-file replacements as well as writes to an existing file."""
from pathlib import Path
from threading import RLock

from management_portal.notifications.file_watch import RecursiveFileChangeWatcher
from management_portal.notifications.view_changes import record


_lock = RLock()
_paths = {}
_watcher = None


def _change(raw_path=None):
    path = Path(raw_path) if raw_path else None
    with _lock:
        affected = [(rid, file) for rid, file in _paths.items()
                    if not path or path == file or path in file.parents]
        if affected and path and path.is_dir():
            _watcher.add_directories([path])
    for rid, _ in affected:
        record("watchboard", rid)


def observe(resident_id, path):
    global _watcher
    path = Path(path)
    parent = next((directory for directory in path.parents if directory.is_dir()), None)
    if parent is None:
        return
    with _lock:
        _paths[resident_id] = path
        if _watcher is None:
            _watcher = RecursiveFileChangeWatcher([parent], _change, _change, recursive=False)
            _watcher.start()
        else:
            _watcher.add_directories([parent])
