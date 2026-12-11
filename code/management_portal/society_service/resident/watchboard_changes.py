"""Observe status-file replacements as well as writes to an existing file."""
from _thread import start_new_thread
import logging
import os
from pathlib import Path
from queue import SimpleQueue
import time

from management_portal.notifications.file_watch import RecursiveFileChangeWatcher
from management_portal.notifications.view_changes import record

_LOG = logging.getLogger(__name__)


def _signature(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


class _Subscriptions:
    def __init__(self):
        self.paths = {}
        self.requests = SimpleQueue()
        self.watcher = None

    def observe(self, resident_id, path):
        if self.paths.get(resident_id) == path:
            return
        baseline = _signature(path)
        self.paths[resident_id] = path
        self.requests.put((resident_id, path, baseline))

    def _change(self, raw_path=None):
        path = Path(raw_path) if raw_path else None
        for rid, file in self.paths.copy().items():
            if path is None or path == file or path in file.parents:
                if path and path.is_dir():
                    self._watch_parent(file)
                record("watchboard", rid)

    def _watch_parent(self, file):
        # Recheck after installing so a directory created during registration
        # cannot leave us observing only a more distant ancestor.
        previous = None
        while (parent := next((p for p in file.parents if p.is_dir()), None)) != previous:
            if parent is None:
                break
            self.watcher.add_directories([parent, parent.parent])
            previous = parent

    def _start_watcher(self):
        watcher = RecursiveFileChangeWatcher([], self._change, self._change, recursive=False)
        watcher.start()
        while not (status := watcher.status())["ready"]:
            if status["last_error"]:
                watcher.stop()
                raise OSError(status["last_error"])
            time.sleep(.01)
        self.watcher = watcher

    def run(self):
        try:
            while (request := self.requests.get()) is not None:
                rid, path, baseline = request
                if self.paths.get(rid) != path:
                    continue
                try:
                    if self.watcher is None:
                        self._start_watcher()
                    self._watch_parent(path)
                    # The first read can finish before the directory watch is armed.
                    if self.paths.get(rid) == path and _signature(path) != baseline:
                        record("watchboard", rid)
                except Exception:
                    if self.paths.get(rid) == path:
                        self.paths.pop(rid, None)
                    _LOG.exception("Failed to register Watchboard status changes for %s", rid)
        finally:
            if self.watcher is not None:
                self.watcher.stop()


_by_pid = {}


def observe(resident_id, path):
    pid = os.getpid()
    owner = _by_pid.get(pid)
    if owner is None:
        candidate = _Subscriptions()
        owner = _by_pid.setdefault(pid, candidate)
        if owner is candidate:
            try:
                start_new_thread(owner.run, ())
            except RuntimeError:
                _by_pid.pop(pid, None)
                raise
    owner.observe(resident_id, Path(path))
