"""Reserve the private control directory and supervise the independent container owner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from contextlib import contextmanager
from hashlib import sha256

from management_common.runtime_configuration import configuration
from management_common.process import runtime as process_runtime
from management_common.process.observation import process_identity
from management_common.file.permissions import atomic_write_private_bytes, read_private_bytes
from .errors import ProjectionError


def _write(path: Path, value: dict) -> None:
    atomic_write_private_bytes(path, json.dumps(value, ensure_ascii=False).encode())


def _read(path: Path) -> dict:
    return json.loads(read_private_bytes(path))


_PURPOSE = 'application-container-control-v1:'


def _store():
    from management_common.directory.retention import RetentionStore
    return RetentionStore()


def _key(store, operation):
    return int.from_bytes(sha256((store.database.schema + ':' + operation).encode()).digest()[:8],
                          'big', signed=True)


def _metadata(row):
    return json.loads(row['purpose'][len(_PURPOSE):])


def _save(store, row, metadata):
    row['purpose'] = _PURPOSE + json.dumps(metadata)
    store.database.write(lambda conn: conn.execute(
        f'UPDATE {store.queue.reservations} SET purpose=%s WHERE operation_id=%s AND location=%s',
        (row['purpose'], row['operation_id'], row['location'])))


def _forget(store, row):
    with store.database.transaction() as conn:
        store.queue.lock(conn)
        conn.execute(f'DELETE FROM {store.table} WHERE location=%s AND owner_id=%s',
                     (row['location'], row['operation_id']))
        store.queue.release(row['operation_id'], connection=conn)


def _release(store, row):
    from management_common.directory.paths import cleanup_path
    metadata = _metadata(row)
    if metadata['identity'] is None or not metadata['cleanup_complete']:
        raise RuntimeError('Control cleanup requires confirmed ownership and container cleanup')
    with store.database.transaction() as conn:
        identifier = store.enqueue_cleanup(cleanup_path(row['location']), owner_id=row['operation_id'],
            operation_id=row['operation_id'], actor='application-container-owner', connection=conn,
            allocation_identity=metadata['identity'])
    return store.queue.run_reserved(cleanup_id=identifier, operation_id=row['operation_id'],
                                   identity=metadata['identity'])


@contextmanager
def _control():
    from management_common import secure_paths as fs
    from management_common.directory.paths import cleanup_location, lexical_path
    store = _store()
    current = store.database._current_connection()
    if current is not None and current.in_transaction:
        raise RuntimeError('Control allocation must precede the owner transaction')
    operation = 'application-container:' + uuid.uuid4().hex
    path = lexical_path(Path(tempfile.gettempdir()) / ('portal-build-owner-' + uuid.uuid4().hex))
    metadata = {'identity': None, 'cleanup_complete': False,
                'process_owner': process_identity(), 'ended': False}
    row = dict(operation_id=operation, location=cleanup_location(path), purpose=_PURPOSE + json.dumps(metadata))
    with store.database.advisory_lock(_key(store, operation)):
        reserved = False
        try:
            with fs.open_directory(path.parent) as parent:
                with store.database.transaction() as conn:
                    store.queue.lock(conn)
                    if os.path.lexists(path):
                        raise FileExistsError(str(path))
                    store.declare(path, category='runtime_tmp', owner_id=operation, connection=conn)
                    store.queue.reserve(path, operation_id=operation, purpose=row['purpose'], connection=conn)
                reserved = True
                try:
                    with fs.private_child(parent, path.name, create=True) as directory:
                        fs.sync_directory(parent)
                        info = os.fstat(directory)
                        metadata['identity'] = [info.st_dev, info.st_ino]
                        _save(store, row, metadata)
                except FileExistsError:
                    _forget(store, row)
                    reserved = False
                    raise
            yield path, store, row
        finally:
            if reserved:
                metadata = _metadata(row)
                metadata['ended'] = True
                _save(store, row, metadata)
                if metadata['cleanup_complete']:
                    _release(store, row)


def run(project: Path, command: list[str], *, config: dict, input=None, mounts=(),
        writable_cache=None, network=False, readonly_project=False, timeout=360, limit=67108864):
    with _control() as (control, store, row):
        return _run(control, store, row, project, command, config=config, input=input, mounts=mounts,
                    writable_cache=writable_cache, network=network, readonly_project=readonly_project,
                    timeout=timeout, limit=limit)


def _run(control, store, row, project, command, *, config, input, mounts,
         writable_cache, network, readonly_project, timeout, limit):
    process = None
    receipt = {}
    try:
        name = 'portal-app-build-' + uuid.uuid4().hex
        plan = dict(project=str(project.resolve()), command=command, config=config, name=name,
                    token=uuid.uuid4().hex, mounts=[(str(p.resolve()), d) for p, d in mounts],
                    writable_cache=str(writable_cache.resolve()) if writable_cache else None,
                    network=network, readonly_project=readonly_project, timeout=timeout, limit=limit,
                    has_input=input is not None)
        _write(control / 'plan.json', plan)
        if input is not None:
            atomic_write_private_bytes(control / 'input', input)
        # This trusted Python owner uses the caller's instance. Docker and the
        # build itself receive their own environments in _container_command_owned.
        runtime = configuration()
        environment = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
        environment.update(PORTAL_INSTANCE_ROOT=str(runtime.manifest.root),
                           PORTAL_DEPLOYMENT=runtime.deployment,
                           TMPDIR=str(control.parent), TEMP=str(control.parent), TMP=str(control.parent),
                           PATH=os.defpath, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
        process = process_runtime.spawn_process(
            [sys.executable, '-m', 'management_portal.workbench.application_container_owner', str(control)],
            cwd=str(Path(__file__).resolve().parents[2]), env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            tree_id=name + '-owner', kill_on_owner_exit=False,
        )
        process.wait(timeout=timeout + 450)
        receipt = _read(control / 'result.json')
        if receipt.get('cleanup_complete') is not True:
            raise ProjectionError('projection.application_cleanup', f'构建容器清理未确认，恢复计划：{control}')
        if process.returncode or receipt.get('error'):
            raise ProjectionError(receipt.get('code') or 'projection.application_build',
                                  receipt.get('error') or f'构建进程异常退出（{process.returncode}）')
        output = read_private_bytes(control / 'output')
        if len(output) > limit:
            raise ProjectionError('projection.application_size', '构建输出超出限制')
        return output
    finally:
        if process is not None:
            process.stdin.close()  # Cancellation/parent exit gives the owner EOF.
            try:
                process.wait(timeout=270)
            except subprocess.TimeoutExpired:
                process_runtime.terminate_process_tree(process, force=True)
            if (control / 'result.json').is_file():
                receipt = _read(control / 'result.json')
            if receipt.get('cleanup_complete') is not True:
                # Never discard recovery material merely because the CLI died.
                raise ProjectionError('projection.application_cleanup', f'构建容器清理未确认，恢复计划：{control}')
            process_runtime.terminate_process_tree(process, force=True)
        metadata = _metadata(row)
        metadata['cleanup_complete'] = True
        _save(store, row, metadata)
