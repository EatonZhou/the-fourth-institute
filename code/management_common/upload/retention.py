"""Upload writer/consumer hooks and reconciliation of directly removed files."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import json
import os
import stat
from pathlib import Path

from .. import secure_paths
from ..clock import utc_now
from ..file.lock import lock_stream
from ..directory.retention import RetentionStore
from ..directory.paths import cleanup_location, lexical_path
from ..resource.lifecycle import record_allocation
from ..secure_paths import directory_unchanged, open_child, open_directory, stat_child
from .layout import payload_parent


CHAT_PURPOSE = 'conversation_attachment'


def _chat_metadata(directory):
    try:
        with open_directory(directory) as parent:
            fd = open_child(parent, 'meta.json', os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    raise ValueError('Invalid upload metadata')
                meta = json.loads(stream.read(65537))
    except FileNotFoundError:
        return None
    if not isinstance(meta, dict):
        raise ValueError('Invalid upload metadata')
    if meta.get('purpose') != CHAT_PURPOSE:
        return None
    if meta.get('upload_id') != directory.name:
        raise ValueError('Upload handle differs from metadata')
    # Early flat-layout records sometimes lack created_at. The metadata write
    # is the earliest observable upload event still available for them.
    if not meta.get('created_at'):
        meta['created_at'] = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
    return meta


def legacy_chat_registration(row):
    """Old rows can be selected by Resident deletion before the first hourly pass."""
    from ..directory.paths import cleanup_path
    from ..portal.paths import path
    if row['category'] not in ('object_data', 'unused_upload'):
        return False
    directory = cleanup_path(row['location'])
    return (directory.name.startswith('upload_') and directory.parent == path('uploads')
            and _chat_metadata(directory) is not None)


def _queue_chat(directory, store, connection):
    store.queue.lock(connection)
    if store.queue.pending_at(directory, connection=connection):
        return False
    store.queue.assert_available(directory, connection=connection)
    store.enqueue_cleanup(directory, owner_id=directory.name, operation_id='upload:' + directory.name,
                          actor='upload-retention', connection=connection)
    return True


def sweep_chat(root, *, now=None):
    """Use the shared upload clock. Only expired handles need a cleanup transaction."""
    from ..runtime_configuration import configuration
    days = int(configuration().option('PORTAL_CHAT_ATTACHMENT_RETENTION_DAYS'))
    if days < 1:
        raise ValueError('Attachment retention must be at least one day')
    cutoff = (now or utc_now()) - timedelta(days=days)
    report = {'queued': 0, 'errors': []}
    root = Path(root)
    store = RetentionStore()

    def eligible(directory, parent):
        meta = _chat_metadata(directory)
        if meta is None:
            return False
        stamp = datetime.fromisoformat(meta['created_at'].replace('Z', '+00:00'))
        return stamp <= cutoff or (meta.get('ready') is True
                                   and _missing_reason(parent, directory.name) == 'payload')

    try:
        with open_directory(root) as parent, secure_paths.scandir(parent) as entries:
            for entry in entries:
                if not entry.name.startswith('upload_') or not entry.name[7:].isalnum():
                    continue
                directory = root / entry.name
                try:
                    if not eligible(directory, parent):
                        continue
                    with upload_write_lock(directory), store.database.transaction() as conn:
                        if directory_unchanged(parent, root) and eligible(directory, parent):
                            report['queued'] += _queue_chat(directory, store, conn)
                except (FileNotFoundError, FileExistsError):
                    continue
                except (ValueError, OSError, KeyError, TypeError) as error:
                    report['errors'].append(f'{entry.name}: {error}')
    except FileNotFoundError:
        pass
    return report


@contextmanager
def upload_write_lock(directory):
    with open_directory(directory) as parent:
        fd = open_child(parent, '.write.lock', os.O_CREAT | os.O_RDWR)
    with os.fdopen(fd, 'a+b') as stream, lock_stream(stream):
        yield


def created(directory, *, upload_id, created_at, purpose=None, connection=None):
    if purpose == CHAT_PURPOSE:
        directory = lexical_path(directory)
        root = directory.parent
        with open_directory(root.anchor, root.parts[1:], create=True) as parent:
            if os.name == 'nt':
                directory.mkdir()
            else:
                os.mkdir(directory.name, dir_fd=parent)
        record_allocation(upload_id)
        return
    stamp = datetime.fromisoformat(created_at.replace('Z', '+00:00')) if isinstance(created_at, str) else created_at
    directory = lexical_path(directory)
    retention = RetentionStore()
    with nullcontext(connection) if connection is not None else retention.database.transaction() as conn:
        retention.declare(directory, category='unused_upload', owner_id=upload_id,
                          created_at=stamp, connection=conn)
        # Registration and the empty directory become visible together to
        # reconciliation. Missing metadata then means a writer is unfinished.
        with open_directory(directory.anchor, directory.parts[1:], create=True):
            pass
    record_allocation(upload_id)


def consumed(directory, *, owner_id, connection=None):
    meta = _chat_metadata(directory)
    if meta is not None:
        if not meta.get('ready') or RetentionStore().queue.pending_at(directory, connection=connection):
            raise ValueError('Chat attachment is unavailable')
        return
    RetentionStore().used(directory, owner_id=owner_id, connection=connection)


def deleted(directory, *, connection=None):
    if _chat_metadata(directory) is not None:
        store = RetentionStore()
        with upload_write_lock(directory), (nullcontext(connection) if connection is not None
                                           else store.database.transaction()) as conn:
            return _queue_chat(directory, store, conn)
    removed = RetentionStore().release_path(directory, connection=connection)
    if not removed:
        if not os.path.lexists(directory):
            return False
        raise ValueError('Upload retention registration is missing; complete the offline migration first')
    return True


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _absent(directory, name):
    try:
        stat_child(directory, name)
    except FileNotFoundError:
        return True
    return False


def _payload_absent(directory, meta):
    try:
        with payload_parent(directory, meta) as (parent, name):
            return _absent(parent, name)
    except FileNotFoundError:
        return True  # The containing payload directory itself was removed.


def _missing_reason(root, name):
    """Only stable absence of a directory or a ready payload proves deletion."""
    if _absent(root, name):
        return 'directory' if _absent(root, name) else None
    descriptor = open_child(root, name, os.O_RDONLY, is_directory=True)
    try:
        directory = os.fstat(descriptor)
        try:
            metadata = open_child(descriptor, 'meta.json', os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
        except FileNotFoundError:
            return None  # Includes the initial metadata write and an unfinished upload.
        with os.fdopen(metadata, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > 65536:
                raise ValueError('Upload metadata must be a small regular file')
            meta = json.loads(stream.read(65537))
            if _version(before) != _version(os.fstat(stream.fileno())):
                return None
        if not isinstance(meta, dict) or meta.get('ready') is not True:
            return None
        if not _payload_absent(descriptor, meta):
            return None  # Content, size and mtime changes are ordinary edits.
        try:
            # An atomic metadata replacement, a new temporary metadata file or
            # a replaced directory invalidates this observation. Retry next run.
            if (_version(before) != _version(stat_child(descriptor, 'meta.json'))
                    or _version(directory) != _version(stat_child(root, name))):
                return None
            return 'payload' if _payload_absent(descriptor, meta) else None
        except FileNotFoundError:
            return None
    finally:
        os.close(descriptor)


def reconcile_missing(root):
    """Retire registered uploads whose files were removed with system tools.

    The existing cleanup queue removes remaining sidecars. Unreadable roots,
    incomplete metadata and I/O failures never establish payload absence.
    """
    report = {'root_available': False, 'checked': 0, 'released': 0, 'kept': 0,
              'missing_directories': 0, 'missing_payloads': 0, 'errors': []}
    try:
        root = lexical_path(root)
        with open_directory(root) as descriptor:
            report['root_available'] = True
            retention = RetentionStore()
            paths = retention.registered_children(root, categories=('unused_upload', 'object_data'))
            for directory in paths:
                if (directory.parent != root or not directory.name.startswith('upload_')
                        or not directory.name[7:].isalnum()):
                    continue
                report['checked'] += 1
                try:
                    with retention.database.transaction() as connection:
                        # Serialize with registration, consumption, moves and
                        # queue workers. Reservations also protect in-flight moves.
                        retention.queue.assert_available(directory, connection=connection)
                        if not directory_unchanged(descriptor, root):
                            report['root_available'] = False
                            report['errors'].append('Upload root changed during reconciliation')
                            break
                        reason = _missing_reason(descriptor, directory.name)
                        if not directory_unchanged(descriptor, root):
                            report['root_available'] = False
                            report['errors'].append('Upload root changed during reconciliation')
                            break
                        if reason and retention.release_path(directory, connection=connection):
                            report['released'] += 1
                            report['missing_directories' if reason == 'directory' else 'missing_payloads'] += 1
                        else:
                            if _chat_metadata(directory) is not None:
                                retention.forget_upload_registration(cleanup_location(directory), connection=connection)
                            report['kept'] += 1
                except FileExistsError:
                    report['kept'] += 1  # Another lifecycle operation owns the path.
                except (OSError, ValueError) as error:
                    report['errors'].append(f'{directory.name}: {error}')
    except FileNotFoundError:
        pass  # An absent upload root is not evidence about any individual upload.
    except (OSError, ValueError) as error:
        report['errors'].append(f'upload root: {error}')
    return report
