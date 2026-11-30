"""Refresh the expensive shared storage survey outside an ISA request."""
import json
from pathlib import Path
from threading import Lock, Thread
import time

from management_common.configuration_files import atomic_json
from management_common.file.lock import try_lock_descriptor, unlock_descriptor
from management_common.instance.manifest import AREAS, current_instance
from management_common.disk_accounting import shared_usage

REFRESH_SECONDS = 3600
_guard = Lock()
_running = set()


def _current(path, roots):
    try:
        report = json.loads(path.read_text(encoding='utf-8'))
        age = time.time() - report['observed_at_unix']
        if report.get('roots') == roots and 0 <= age < REFRESH_SECONDS:
            return report['result']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _refresh(path, lock, roots):
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open('a+b') as stream:
            fd = stream.fileno()
            if not try_lock_descriptor(fd):
                return
            try:
                if _current(path, roots) is not None:
                    return
                try:
                    result = shared_usage(roots)
                except Exception as error:
                    result = {'status': 'unavailable', 'devices': [], 'errors': [{'path': '', 'error': str(error)}]}
                atomic_json(path, {'roots': roots, 'observed_at_unix': time.time(), 'result': result})
            finally:
                unlock_descriptor(fd)
    finally:
        with _guard:
            _running.discard(path)


def observe_shared_storage():
    instance = current_instance()
    roots = [str(instance.area(area)) for area in AREAS]
    cache = instance.directory('cache') / 'shared-storage.json'
    report = _current(cache, roots)
    if report is not None:
        return report
    with _guard:
        if cache not in _running:
            _running.add(cache)
            worker = Thread(target=_refresh, args=(cache, instance.directory('runtime') / 'shared-storage.lock', roots),
                            name='portal-shared-storage', daemon=True)
            worker.start()
    return {'status': 'pending', 'devices': [], 'errors': []}
