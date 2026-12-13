"""A build-owned process survives Web exit long enough to clean daemon state.

stdin is a lifetime pipe, never build input. Private control files are not mounted
into the container. Unconfirmed cleanup retains the plan for explicit recovery.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading

from management_common.file.permissions import atomic_write_private_bytes, ensure_private_directory, read_private_bytes
from management_common.process import runtime as process_runtime
from management_common.process.observation import process_is_alive

from .application_container_control import (
    _PURPOSE, _forget, _key, _metadata, _read, _release, _save, _store, _write,
    _control as _control, run as run, tempfile as tempfile, uuid as uuid,
)


def worker(control: Path) -> int:
    from . import application_build as build
    ensure_private_directory(control)
    plan = _read(control / 'plan.json')
    stopped = threading.Event()
    threading.Thread(target=process_runtime.watch_parent_pipe, args=(stopped,), daemon=True).start()
    receipt = {'cleanup_complete': True, 'error': '', 'code': ''}
    try:
        output = build._container_command_owned(
            Path(plan['project']), plan['command'], config=plan['config'], stop=stopped,
            name=plan['name'], token=plan['token'], receipt=receipt,
            input=read_private_bytes(control / 'input') if plan['has_input'] else None,
            mounts=tuple((Path(p), d) for p, d in plan['mounts']),
            writable_cache=Path(plan['writable_cache']) if plan['writable_cache'] else None,
            network=plan['network'], readonly_project=plan['readonly_project'],
            timeout=plan['timeout'], limit=plan['limit'],
        )
        atomic_write_private_bytes(control / 'output', output)
        return 0
    except BaseException as error:
        receipt.update(error=str(error), code=getattr(error, 'code', 'projection.application_build'))
        return 1
    finally:
        _write(control / 'result.json', receipt)


def _row(store, control):
    from management_common.directory.paths import cleanup_location
    with store.database.read() as conn:
        row = conn.execute(f'SELECT * FROM {store.queue.reservations} WHERE location=%s '
                           'AND starts_with(purpose,%s)', (cleanup_location(control), _PURPOSE)).fetchone()
        return dict(row) if row else None


def _confirmed(store, row, control):
    metadata = _metadata(row)
    if metadata['cleanup_complete']:
        return True  # Persisted before cleanup can move/delete the receipt itself.
    if metadata['identity'] is None:
        if os.path.lexists(control):
            raise FileExistsError('Unproven control allocation retained: ' + str(control))
        _forget(store, row)
        return False
    info = control.lstat()
    if control.is_symlink() or [info.st_dev, info.st_ino] != metadata['identity']:
        raise ValueError('Control directory ownership changed: ' + str(control))
    try:
        receipt = _read(control / 'result.json')
    except FileNotFoundError:
        return False
    if receipt.get('cleanup_complete') is not True:
        return False
    metadata['cleanup_complete'] = True
    _save(store, row, metadata)
    return True


def recover_completed_controls():
    """Require parent end/death, a free lease, and confirmed container cleanup."""
    from management_common.directory.paths import cleanup_path
    store = _store()
    report = {'active': [], 'cleanup': [], 'errors': []}
    with store.database.read() as conn:
        candidates = conn.execute(f'SELECT * FROM {store.queue.reservations} WHERE starts_with(purpose,%s)',
                                  (_PURPOSE,)).fetchall()
    for candidate in candidates:
        control = cleanup_path(candidate['location'])
        try:
            with store.database.advisory_lock(_key(store, candidate['operation_id']), blocking=False) as acquired:
                if not acquired:
                    report['active'].append(str(control))
                    continue
                row = _row(store, control)
                if row and _parent_active(row):
                    report['active'].append(str(control))
                    continue
                if row and row['operation_id'] == candidate['operation_id'] and _confirmed(store, row, control):
                    outcome = _release(store, row)
                    report['cleanup'].append(outcome)
                    if outcome['last_error']:
                        report['errors'].append(outcome['last_error'])
        except Exception as error:
            report['errors'].append(f'{control}: {error}')
    return report


def _parent_active(row):
    metadata = _metadata(row)
    return metadata.get('ended') is not True and process_is_alive(metadata.get('process_owner'))


def recover(control: Path) -> None:
    """Explicit daemon cleanup, even in the original caller after run has failed."""
    from . import application_build as build
    from management_common.file.retention import temporary_directory
    store = _store()
    row = _row(store, control)
    if row is None:
        if os.path.lexists(control):
            raise ValueError('Control ownership is not registered: ' + str(control))
        return
    operation = row['operation_id']
    with store.database.advisory_lock(_key(store, operation), blocking=False) as acquired:
        if not acquired:
            raise RuntimeError('Control parent is active')
        row = _row(store, control)
        if row is None or row['operation_id'] != operation:
            return
        if _parent_active(row):
            raise RuntimeError('Control parent is active or its process state is unknown')
        if _confirmed(store, row, control):
            _release(store, row)
            return
        # No receipt means the worker has not confirmed its terminal state.
        receipt = _read(control / 'result.json')
        plan = _read(control / 'plan.json')
        with temporary_directory(prefix='portal-build-recover-') as private:
            config = plan['config']
            env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'TEMP', 'TMP') if k in os.environ}
            env.update(PATH=os.defpath, HOME=private, USERPROFILE=private, DOCKER_CONFIG=private)
            prefix = [config['docker_executable'], '--host', config['docker_endpoint'], '--config', private]
            def cli(args):
                return build._docker_cli([*prefix, *args], env=env, timeout=45, limit=1048576)
            build._remove_owned_container(cli, plan['name'], plan['token'], receipt.get('create_observed', False))
        receipt['cleanup_complete'] = True
        _write(control / 'result.json', receipt)
        if _confirmed(store, row, control):
            _release(store, row)


if __name__ == '__main__':
    if len(sys.argv) == 2:
        raise SystemExit(worker(Path(sys.argv[1])))
    if len(sys.argv) == 3 and sys.argv[1] == '--recover':
        recover(Path(sys.argv[2]))
    else:
        raise SystemExit('usage: application_container_owner [--recover] CONTROL_DIRECTORY')
