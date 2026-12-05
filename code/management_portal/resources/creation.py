"""Durable creation of file-backed objects.

The domain chooses initial contents and commits its registration. This module
owns operation identity, path reservations and proof of filesystem ownership.
Only a staged inode recorded before publication can be resumed at a target.
"""
from contextlib import contextmanager, nullcontext, ExitStack
from dataclasses import dataclass
from typing import Callable, ContextManager
from contextvars import ContextVar
import hashlib
import json
import os
from uuid import uuid4

from management_common.database.time import decode_times
from management_common.filesystem_paths import filesystem_path
from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.paths import assert_missing_location, cleanup_location, cleanup_path, lexical_path, rename_directory_no_replace, remove_path
from management_common.portal.database import portal_database
from management_common.resource.lifecycle import current_lifecycle, LifecycleStore
from management_common.process.observation import process_identity, process_is_alive
from management_common.lifetime_execution_lease import execution_lease


_OPERATION = ContextVar('resource_creation_operation', default='')
_EXPIRY_OWNER = ContextVar('resource_creation_expiry_owner', default=None)
_AUTHORITY = ContextVar('resource_creation_authority', default=None)


@contextmanager
def delegated_creation_expiry(operation_id):
    """The request journal owns expiry for this exact child creation."""
    token = _EXPIRY_OWNER.set(operation_id)
    try:
        yield
    finally:
        _EXPIRY_OWNER.reset(token)


@contextmanager
def creation_authority(check):
    """Carry the delegating domain's execution fence through creation effects."""
    token = _AUTHORITY.set(check)
    try:
        yield
    finally:
        _AUTHORITY.reset(token)


def assert_creation_authority():
    check = _AUTHORITY.get()
    if check is not None:
        check()


@dataclass(frozen=True)
class SynchronousCreationCompletion:
    """Internal domain attestation, issued under original execution exclusion.

    Only the missing legacy receipt case may use this. It never represents a
    historical writer receipt and cannot override any existing writer metadata.
    """
    operation_id: str
    instruction_id: str


SynchronousCompletionVerifier = Callable[[dict, object], ContextManager[SynchronousCreationCompletion]]


class _CreationWriter:
    """Creation's existing journal owns the writer as well as its inodes.

    A free PG lock only serializes claims. An end receipt or observed Python
    death and exclusive execution admission (including native children) are
    required before another writer can touch its files.
    """
    def __init__(self, db, key, session, *, cleanup=False):
        self.db, self.key, self.session = db, key, session
        self.cleanup = cleanup
        self.table = f'"{db.schema}".resource_creations'
        self.receipt = dict(token=uuid4().hex, process=process_identity(), ended=False)
        self.claimed = False

    def claim(self, artifacts, connection, *, new=False, completion=None):
        previous = artifacts[0].get('writer', {}) if artifacts else {}
        proven = (isinstance(completion, SynchronousCreationCompletion)
                  and completion.operation_id == self.key and completion.instruction_id
                  and artifacts and all('writer' not in a for a in artifacts))
        if not new and not proven and previous.get('ended') is not True and process_is_alive(previous.get('process', {})):
            raise RuntimeError('Creation writer ownership is active or unknown')
        if not artifacts:
            raise ValueError('Creation requires at least one artifact')
        artifacts[0]['writer'] = self.receipt
        connection.execute(f'UPDATE {self.table} SET artifacts=%s WHERE operation_id=%s',
                           (json.dumps(artifacts), self.key))
        self.claimed = True

    def check(self, connection=None):
        assert_creation_authority()
        try:
            self.session.execute('SELECT 1')
        except Exception as error:
            raise RuntimeError('Creation execution ownership lost') from error
        if connection is None:
            with self.db.read() as conn:
                return self.check(conn)
        row = connection.execute(f'SELECT artifacts,aborted FROM {self.table} WHERE operation_id=%s FOR UPDATE',
                                 (self.key,)).fetchone()
        if row and row['aborted'] and not self.cleanup:
            raise RuntimeError('Creation operation was cancelled')
        receipt = row['artifacts'][0].get('writer', {}) if row and row['artifacts'] else {}
        if receipt.get('token') != self.receipt['token'] or receipt.get('ended') is not False:
            raise RuntimeError('Creation execution ownership lost')

    def end(self):
        if self.claimed:
            # This receipt is allowed after session loss: the Python stack has
            # unwound and will perform no more file/domain effects. Never save
            # a stale artifact snapshot or replace a successor's receipt here.
            self.db.write(lambda conn: conn.execute(
                f"UPDATE {self.table} SET artifacts=jsonb_set(artifacts, '{{0,writer,ended}}', 'true') "
                "WHERE operation_id=%s AND artifacts->0->'writer'->>'token'=%s",
                (self.key, self.receipt['token'])))


@contextmanager
def _creation_writer(db, key, *, cleanup=False):
    # Both recovery and ordinary writers use this identity. Python end/death
    # receipts remain necessary but cannot override a surviving native tree.
    with execution_lease(key, namespace=db.schema, blocking=False) as acquired:
        if not acquired:
            raise RuntimeError('Creation writer ownership is active or unknown')
        with _creation_session(db, key, cleanup=cleanup) as writer:
            yield writer


def _creation_lock_key(key):
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)


def retire_deleted_creation(connection, kind, resource_id, cause):
    """Called under the matching deletion generation lock, in its owner's transaction."""
    from management_common.portal.database import _database_schema
    from .lifecycle_tasks import archive_completed_creation

    table = f'"{_database_schema("directory_lifecycle")}".resource_creations'
    row = connection.execute(f"SELECT * FROM {table} WHERE resource_id=%s AND completed AND NOT aborted FOR UPDATE NOWAIT",
                             (resource_id,)).fetchone()
    if row is None:
        # Cancellation and unfinished creation still belong to their recovery owner.
        return
    if any(a.get("unproven_stages") for a in row["artifacts"]) or row["expiry_review"]:
        raise RuntimeError("Creation cleanup requires owner review: " + row["operation_id"])
    key = row["operation_id"]
    acquired = connection.execute("SELECT pg_try_advisory_xact_lock(%s) AS acquired",
                                  (_creation_lock_key(key),)).fetchone()["acquired"]
    if not acquired:
        raise RuntimeError("Creation writer is active: " + key)
    archive_completed_creation(connection, decode_times(row, ("created_at",)),
                               deletion_cause=cause, keep_document=kind == "project")
    connection.execute(f"DELETE FROM {table} WHERE resource_id=%s AND operation_id=%s",
                       (resource_id, key))


@contextmanager
def _creation_session(db, key, *, cleanup=False):
    with db.advisory_lock(_creation_lock_key(key), timeout=90, yield_session=True) as session:
        if session is None:
            raise RuntimeError('Creation writer ownership is active or unknown')
        writer = _CreationWriter(db, key, session, cleanup=cleanup)
        try:
            yield writer
        finally:
            writer.end()


def creation_operation_id(operation_id=''):
    return operation_id or _OPERATION.get() or uuid4().hex


def creation_operation_key(actor, operation_id):
    """Pure operation correlation for domain readers; does not initialize stores."""
    if not operation_id:
        raise ValueError('Creation operation correlation requires an operation ID')
    return 'resource-create:' + hashlib.sha256((actor + '\0' + operation_id).encode()).hexdigest()


class CreationDependencyUnknown(ValueError):
    """No complete owner evidence exists; absence must not imply independence."""


def _workspace_dependency_document(ids):
    from management_common.resource.identity import get_resource_type_registry
    if isinstance(ids, (str, bytes, dict)):
        raise ValueError('Workspace dependencies must be an iterable of Workspace IDs')
    values = list(ids)
    registry = get_resource_type_registry()
    for value in values:
        if not isinstance(value, str) or value != value.strip():
            raise ValueError('Workspace dependencies require canonical Workspace IDs')
        registry.validate(value, 'workspace')
    return {'version': 1, 'workspace_ids': sorted(set(values))}


def _workspace_dependency_ids(declaration):
    if (type(declaration) is not dict or set(declaration) - {'version', 'workspace_ids'}
            or not isinstance(declaration.get('workspace_ids'), list)):
        raise ValueError('Workspace dependency declaration requires workspace_ids array')
    ids = declaration['workspace_ids']
    if ids != _workspace_dependency_document(ids)['workspace_ids']:
        raise ValueError('Workspace dependency IDs must be unique and sorted')
    return ids


def _same_workspace_dependencies(left, right):
    if left is None or right is None:
        return left is None and right is None
    try:
        return _workspace_dependency_ids(left) == _workspace_dependency_ids(right)
    except (KeyError, TypeError, ValueError):
        return False


def creation_dependency_record(operation_id, *, connection):
    """Read one target/staging operation in the caller's transaction, without DDL.

    This is an internal owner contract, not an externally exposed journal. A
    legacy NULL declaration remains unknown. Domain readers still interpret
    their own frozen intent and final bindings; path containment is not proof.
    """
    from management_common.portal.database import _database_schema
    table = '"' + _database_schema('directory_lifecycle') + '".resource_creations'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        raise CreationDependencyUnknown('Creation dependency storage is unavailable')
    columns = {row[0] for row in connection.execute(
        'SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND NOT attisdropped', (table,))}
    if 'workspace_dependencies' not in columns:
        raise CreationDependencyUnknown('Creation dependency schema is unavailable')
    rows = connection.execute(f'SELECT operation_id,resource_id,actor,payload,scope_id,artifacts,'
        f'completed,aborted,cleanup_complete,workspace_dependencies FROM {table} '
        'WHERE operation_id=%s OR artifacts @> %s',
        (operation_id, json.dumps([{'stage_operation': operation_id}]))).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise CreationDependencyUnknown('Creation dependency operation is ambiguous')
    result = dict(rows[0])
    declaration = result['workspace_dependencies']
    if declaration is not None:
        try:
            _workspace_dependency_ids(declaration)
            valid = True
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise CreationDependencyUnknown('Creation dependency declaration is invalid')
    artifacts = result.pop('artifacts')
    if not isinstance(artifacts, list) or any(not isinstance(a, dict) for a in artifacts):
        raise CreationDependencyUnknown('Creation artifact correlation is invalid')
    stages = [a['stage_operation'] for a in artifacts if 'stage_operation' in a]
    if any(not isinstance(stage, str) or not stage for stage in stages):
        raise CreationDependencyUnknown('Creation artifact correlation is invalid')
    result['claim_operation_ids'] = sorted({result['operation_id'], *stages})
    return result


def pending_creation_workspace_dependency(workspace_id, *, connection, diagnostics=None):
    """Classify all unpublished identity dependencies, including outside paths.

    No owner initialization, payload interpretation, or hidden operation details
    escape this internal read. Unknown old declarations cannot be treated as an
    empty dependency set. A positive match takes precedence over unknown rows.
    """
    from management_common.portal.database import _database_schema
    def note(reason):
        # This bounded public diagnostic names a proof category, never an
        # operation, path, actor, or count from another owner's private state.
        item = {'source': 'resource_creation', 'reason': reason}
        if diagnostics is not None and item not in diagnostics:
            diagnostics.append(item)
    if not connection.in_transaction:
        raise RuntimeError('Creation dependency classification requires the owner transaction')
    _workspace_dependency_document([workspace_id])
    table = '"' + _database_schema('directory_lifecycle') + '".resource_creations'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        note('schema_unavailable')
        return 'unknown'
    columns = {row[0] for row in connection.execute(
        'SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND NOT attisdropped', (table,))}
    if not {'completed', 'aborted'} <= columns:
        note('terminal_state_unavailable')
        return 'unknown'
    if 'workspace_dependencies' not in columns:
        # The installed old terminal-state schema can prove there are no
        # unpublished operations. Any old live row is still unknown; no DDL or
        # invented empty declarations are needed on this read path.
        pending = connection.execute(f'SELECT 1 FROM {table} WHERE NOT completed AND NOT aborted LIMIT 1').fetchone()
        if pending:
            note('legacy_schema_missing_declaration')
        return 'unknown' if pending else 'independent'
    unknown = False
    for row in connection.execute(f'SELECT workspace_dependencies FROM {table} WHERE NOT completed AND NOT aborted'):
        declaration = row['workspace_dependencies']
        if declaration is None:
            note('missing_declaration')
            unknown = True
            continue
        try:
            _workspace_dependency_ids(declaration)
        except (KeyError, TypeError, ValueError):
            unknown = True
            note('invalid_declaration')
            continue
        if workspace_id in declaration['workspace_ids']:
            note('declared_reference')
            return 'dependent'
    return 'unknown' if unknown else 'independent'


@contextmanager
def creation_operation(operation_id):
    token = _OPERATION.set(operation_id)
    try:
        yield
    finally:
        _OPERATION.reset(token)


def initialize_creation_schema(connection, schema):
    """Initialize the current resource creation schema for a fresh database."""
    table = f'"{schema}".resource_creations'
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (table + ':init',))
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {table} (
        operation_id TEXT PRIMARY KEY, resource_id TEXT NOT NULL UNIQUE,
        actor TEXT NOT NULL, payload JSONB NOT NULL, scope_id TEXT NOT NULL,
        artifacts JSONB NOT NULL, completed BOOLEAN NOT NULL DEFAULT FALSE,
        aborted BOOLEAN NOT NULL DEFAULT FALSE,
        cleanup_complete BOOLEAN NOT NULL DEFAULT FALSE,
        workspace_dependencies JSONB
    )''')
    connection.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
                       "ADD COLUMN IF NOT EXISTS expiry_review TEXT, ADD COLUMN IF NOT EXISTS society_checkpoint JSONB")


def _identity(path):
    info = filesystem_path(path).lstat()
    if filesystem_path(path).is_symlink():
        raise FileExistsError('Creation path is a symbolic link: ' + str(path))
    return [info.st_dev, info.st_ino]


def _assert_identity(path, expected):
    for parent in path.parents:
        if filesystem_path(parent).is_symlink():
            raise FileExistsError('Creation parent was redirected: ' + str(parent))
    if not expected or _identity(path) != expected:
        raise FileExistsError('Creation path was replaced: ' + str(path))


def _remove_owned(path, identity):
    # Do not hand an inode claim to the generic path-only cleanup queue: the
    # path can be replaced before that worker executes it. Creation retains
    # both the claim and reservation until its own deletion succeeds.
    for parent in path.parents:
        if filesystem_path(parent).is_symlink():
            raise FileExistsError('Creation parent was redirected: ' + str(parent))
    if identity is None:
        if filesystem_path(path).exists() or filesystem_path(path).is_symlink():
            raise FileExistsError('Creation path has no ownership proof: ' + str(path))
        return
    # A missing public path may already have been claimed before interruption.
    # The deletion owner must recover that persisted effect before completion.
    remove_path(path, identity=identity)


def _sync(path):
    """Make prepared contents durable before committing publication evidence."""
    children = list(filesystem_path(path).rglob('*')) if filesystem_path(path).is_dir() else []
    for item in [*children, path, path.parent]:
        if not filesystem_path(item).is_symlink() and not (os.name == 'nt' and filesystem_path(item).is_dir()):
            # Windows FlushFileBuffers requires a write-capable handle. The
            # CRT reports EBADF when fsync receives a read-only descriptor.
            descriptor = os.open(filesystem_path(item), os.O_RDWR if os.name == 'nt' else os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)


class Creation:
    def _prepare_identity(self, connection):
        """Domain-specific identity transition, atomic with the new intent."""

    def _check_identity(self, connection):
        """Normal creation never reuses a deleted identity."""
        from .directory.registrations import is_deleted
        from management_common.tasks.store import read_task
        from management_common.portal.database import _database_schema
        # A writer can already hold the journal or directory lock. Retry instead
        # of waiting behind deletion while holding either of those locks.
        identity_key = _database_schema("resource_registry") + ":deleted-identity:" + self.resource_id
        if not connection.execute("SELECT pg_try_advisory_xact_lock_shared(hashtextextended(%s,0))",
                                  (identity_key,)).fetchone()[0]:
            raise RuntimeError("Resource identity transition is in progress")
        deleted = is_deleted(self.resource_id, connection=connection)
        task = read_task(connection, "resource-creation", self.key)
        if task and task["result_ref"].get("retired"):
            raise ValueError("Creation operation belongs to a retired instance")
        if deleted:
            raise KeyError(self.resource_id)

    def _complete_registration(self, connection):
        self.registrations.complete(self.resource_id, connection=connection)

    @contextmanager
    def retire_previous_instance(self):
        """Give a name-owning domain a transaction-bound archival operation.

        The domain must separately prove deletion and serialize name reuse.
        This owner excludes the old writer/cleanup and preserves operation
        identity forever, including its arguments and filesystem receipts.
        """
        with self.db.read() as conn:
            row = conn.execute(f'SELECT operation_id FROM {self.table} WHERE resource_id=%s',
                               (self.resource_id,)).fetchone()
        key = row['operation_id'] if row else None
        if key == self.key:
            raise ValueError('Creation operation belongs to a retired instance')
        with _creation_writer(self.db, key, cleanup=True) if key else nullcontext():
            def archive(connection, cause):
                previous = connection.execute(f'SELECT * FROM {self.table} WHERE resource_id=%s FOR UPDATE',
                                              (self.resource_id,)).fetchone()
                if (previous['operation_id'] if previous else None) != key:
                    raise RuntimeError('Previous creation changed before name reuse')
                from .lifecycle_tasks import retired_project_creation
                if previous is None:
                    previous = retired_project_creation(connection, self.resource_id, cause)
                    if previous is None:
                        return
                if not previous['completed'] or previous['aborted']:
                    raise RuntimeError('Previous creation cleanup is pending')
                for artifact in previous['artifacts']:
                    locations = [artifact['path'], *([artifact['stage']] if artifact.get('stage') else []),
                                 *[stage['path'] for stage in artifact.get('unproven_stages', [])]]
                    for location in locations:
                        path = cleanup_path(location)
                        assert_missing_location(path)
                        self.queue.assert_available(path, connection=connection)
                if key is None:
                    return  # Already archived by the deletion cleanup transaction.
                from .lifecycle_tasks import archive_completed_creation
                archive_completed_creation(connection, decode_times(previous, ("created_at",)))
                connection.execute(f'DELETE FROM {self.table} WHERE operation_id=%s', (key,))
            yield archive

    def __init__(self, resource_id, *, actor, payload, operation_id='', workspace_dependencies=None):
        operation_id = creation_operation_id(operation_id)
        self.owner_handles_expiry = operation_id == _EXPIRY_OWNER.get()
        self.key = creation_operation_key(actor, operation_id)
        self.resource_id = resource_id
        self.actor = actor
        self.payload = dict(payload)
        self.workspace_dependencies = (None if workspace_dependencies is None else
                                       _workspace_dependency_document(workspace_dependencies))
        self.db = portal_database(schema='directory_lifecycle')
        self.table = f'"{self.db.schema}".resource_creations'
        self.queue = get_directory_cleanup_store()
        from .registration import ResourceRegistrationStore
        self.registrations = ResourceRegistrationStore()
        self.lifecycle = LifecycleStore() if current_lifecycle() else None
        self._active = False
        self._legacy_workspace_replay = False

    @contextmanager
    def prepare(self, artifacts, *, legacy_workspace_replay=False):
        """Persist intent before any filesystem effect; artifacts are (path, kind)."""
        from .directory.registrations import assert_empty_location
        self._legacy_workspace_replay = legacy_workspace_replay
        self.scope_id = current_lifecycle()
        self.lifecycle = LifecycleStore() if self.scope_id else None
        lease = self.lifecycle.owner_lease(self.scope_id) if self.lifecycle else nullcontext()
        with lease, _creation_writer(self.db, self.key) as self.writer:
            with self.db.transaction() as conn:
                self._assert_scope_open(conn)
                self.queue.lock(conn)
                self._prepare_identity(conn)
                row = conn.execute(f'SELECT * FROM {self.table} WHERE operation_id=%s', (self.key,)).fetchone()
                if legacy_workspace_replay:
                    # Revalidate the replay selection under the same lease and lock as the claim.
                    expected_artifacts = [(cleanup_location(path), kind) for path, kind in artifacts]
                    if (not row or row['scope_id'] != self.scope_id or
                            [(a['path'], a['kind']) for a in row['artifacts']] != expected_artifacts):
                        raise CreationDependencyUnknown('Legacy Workspace replay requires its original operation and target')
                    self.assert_workspace_dependencies((), connection=conn)
                if row:
                    if row['aborted']:
                        raise ValueError('Creation operation was aborted')
                    if (row['resource_id'], row['actor'], row['payload']) != (self.resource_id, self.actor, self.payload):
                        raise ValueError('Creation operation ID was already used with different arguments')
                    if not row['completed'] and row['scope_id'] != current_lifecycle():
                        raise ValueError('Unfinished creation belongs to another resource lifecycle')
                    if not row['completed'] and not legacy_workspace_replay and not _same_workspace_dependencies(row['workspace_dependencies'], self.workspace_dependencies):
                        raise CreationDependencyUnknown('Creation Workspace dependency declaration changed')
                    self.artifacts = row['artifacts']
                    self.completed = row['completed']
                    self._check_identity(conn)
                else:
                    self._check_identity(conn)
                    self.artifacts = []
                    for path, kind in artifacts:
                        path = lexical_path(path)
                        for parent in (path, *path.parents):
                            if filesystem_path(parent).is_symlink():
                                raise FileExistsError('Creation path contains a symbolic link: ' + str(parent))
                        if kind == 'existing_directory':
                            self.queue.assert_available(path, connection=conn)
                            if not filesystem_path(path).is_dir():
                                raise FileNotFoundError('A registered directory must already exist')
                            artifact = {'identity': _identity(path), 'ready': True}
                        elif kind in {'file', 'directory'}:
                            assert_empty_location(path, connection=conn)
                            artifact = {}
                        else:
                            raise ValueError('Unknown creation artifact kind: ' + kind)
                        self.artifacts.append({**artifact, 'path': cleanup_location(path), 'kind': kind})
                    conn.execute(f'INSERT INTO {self.table} (operation_id,resource_id,actor,payload,scope_id,artifacts,workspace_dependencies) '
                                 'VALUES (%s,%s,%s,%s,%s,%s,%s)',
                                 (self.key, self.resource_id, self.actor, json.dumps(self.payload),
                                  current_lifecycle(), json.dumps(self.artifacts),
                                  json.dumps(self.workspace_dependencies) if self.workspace_dependencies is not None else None))
                    if not self.scope_id and not self.owner_handles_expiry:
                        from .lifecycle_tasks import CREATION, enqueue_deadline
                        enqueue_deadline(conn, CREATION, self.key, subject=self.resource_id, actor=self.actor)
                    self.completed = False
                if not self.completed:
                    if self.workspace_dependencies is not None and not legacy_workspace_replay:
                        self.assert_workspace_dependencies((), connection=conn)
                    for artifact in self.artifacts:
                        self.queue.reserve(cleanup_path(artifact['path']), operation_id=self.key, purpose='resource_creation', connection=conn)
                    self.writer.claim(self.artifacts, conn, new=row is None)
                    self.writer.check(conn)
                # Registration is the authoritative completion checkpoint.
                # Replaying it reads the original result; it acquires no file
                # authority and must not replace even an unknown writer receipt.
            self._active = True
            try:
                yield self
            finally:
                self._active = False

    @property
    def paths(self):
        return [cleanup_path(item['path']) for item in self.artifacts]

    def _save(self, connection):
        self.assert_owned(connection)
        connection.execute(f'UPDATE {self.table} SET artifacts=%s WHERE operation_id=%s',
                           (json.dumps(self.artifacts), self.key))

    def assert_owned(self, connection=None):
        if not self._active:
            raise RuntimeError('Creation requires an active preparation lease')
        if self.completed:
            raise RuntimeError('Completed creation is read-only')
        self.writer.check(connection)

    def assert_workspace_dependencies(self, ids, *, connection):
        """Fence declared references before claims and at the domain commit.

        The caller owns proving its *complete* binding set and active rows,
        including defaults/newly-created owned Workspaces. Existing declarations
        are immutable and are never reconstructed from a retry's new payload.
        """
        self.queue.lock(connection)
        record = creation_dependency_record(self.key, connection=connection)
        declaration = record['workspace_dependencies'] if record else None
        if self._legacy_workspace_replay:
            sources = (self.workspace_dependencies or {}).get('workspace_ids', [])
            if (not sources or not record or record['aborted'] or declaration is not None or
                    (record['operation_id'], record['resource_id'], record['actor'],
                     record['scope_id'], record['payload']) !=
                    (self.key, self.resource_id, self.actor, self.scope_id, self.payload)):
                raise CreationDependencyUnknown('Legacy Workspace replay requires its original NULL declaration')
            from .workspace.store import get_workspace_store
            if set(get_workspace_store().rows(sources, connection=connection)) != set(sources):
                raise ValueError('Creation Workspace dependency is no longer active')
            return
        if declaration is None or not _same_workspace_dependencies(declaration, self.workspace_dependencies):
            raise CreationDependencyUnknown('Creation Workspace dependency declaration is missing or changed')
        actual = _workspace_dependency_document(ids)['workspace_ids']
        if not set(actual) <= set(declaration['workspace_ids']):
            raise ValueError('Creation bindings exceed declared Workspace dependencies')
        from .directory.registrations import is_deleted
        if any(is_deleted(identity, connection=connection) for identity in declaration['workspace_ids']):
            raise ValueError('Creation Workspace dependency was retired')

    def _assert_scope_open(self, connection):
        if self.lifecycle:
            self.lifecycle.assert_open(self.scope_id, connection=connection)
        parent_id = self.payload.get('parent_id')
        if parent_id:
            from .directory.registrations import is_deleted
            if is_deleted(parent_id, connection=connection):
                raise KeyError('Creation parent was deleted: ' + parent_id)

    def publish(self, initialize):
        """Build each artifact in private staging, then publish without replacing."""
        if not self._active:
            raise RuntimeError('Creation requires an active preparation lease')
        if self.completed:
            return
        with self.db.transaction() as conn:
            self.assert_owned(conn)
            self._assert_scope_open(conn)
        for index, artifact in enumerate(self.artifacts):
            self.assert_owned()
            target = cleanup_path(artifact['path'])
            if artifact['kind'] == 'existing_directory':
                _assert_identity(target, artifact['identity'])
                continue
            for parent in target.parents:
                if filesystem_path(parent).is_symlink():
                    raise FileExistsError('Creation parent was redirected: ' + str(parent))
            if filesystem_path(target).exists() or filesystem_path(target).is_symlink():
                _assert_identity(target, artifact.get('identity'))
                if not artifact.get('ready'):
                    raise FileExistsError('Unprepared creation target: ' + str(target))
                continue
            assert_missing_location(target)
            stage = cleanup_path(artifact['stage']) if artifact.get('stage') else None
            if stage and artifact.get('identity') and (artifact.get('ready') or filesystem_path(stage).exists() or filesystem_path(stage).is_symlink()):
                _assert_identity(stage, artifact['identity'])
            if not artifact.get('ready'):
                # An interrupted initializer is never merged into a new attempt.
                # Its known inode can be cleaned; an unproven path is untouched.
                with self.db.transaction() as conn:
                    self.assert_owned(conn)
                    self.queue.lock(conn)
                    if stage and artifact.get('identity'):
                        if artifact.get('git_dependency'):
                            from .creation_git import GitWorktreeCreation
                            GitWorktreeCreation(artifact, lambda: self.db.write(self._save), self.key, check=self.assert_owned).cleanup()
                        self.assert_owned(conn)
                        _remove_owned(stage, artifact['identity'])
                        self.queue.release(artifact['stage_operation'], connection=conn)
                    elif stage:
                        # A crash between exclusive mkdir/open and saving the
                        # inode leaves no safe proof. Keep this path reserved
                        # and recorded instead of deleting or silently losing it.
                        artifact.setdefault('unproven_stages', []).append({
                            'path': artifact['stage'], 'operation_id': artifact['stage_operation'],
                        })
                    stage = target.parent / ('.tfi-create-' + uuid4().hex)
                    artifact.update(stage=cleanup_location(stage), identity=None, ready=False,
                                    stage_operation=self.key + ':stage:' + uuid4().hex)
                    self.queue.reserve(stage, operation_id=artifact['stage_operation'], purpose='resource_creation', connection=conn)
                    self._save(conn)
                filesystem_path(target.parent).mkdir(parents=True, exist_ok=True)
                if artifact['kind'] == 'directory':
                    filesystem_path(stage).mkdir()
                else:
                    filesystem_path(stage).touch(exist_ok=False)
                artifact['identity'] = _identity(stage)
                self.db.write(self._save)
                initialize(index, stage)
                self.assert_owned()
                if artifact['kind'] == 'directory':
                    _assert_identity(stage, artifact['identity'])
                _sync(stage)
                # Atomic-writing initializers may replace the staging file.
                artifact['identity'] = _identity(stage)
                artifact['ready'] = True
                self.db.write(self._save)
            _assert_identity(stage, artifact['identity'])
            self.assert_owned()
            rename_directory_no_replace(stage, target)
            if os.name != 'nt':
                descriptor = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)

    @contextmanager
    def identity_registration(self, connection):
        """Publish first identity rows under this live creation's durable claims.

        Enter before authority SQL, and keep registration() inside this scope.
        Claims protect physical cleanup while the owner transaction writes;
        registration() still performs the final locked conflict check and
        releases those claims in that same transaction.
        """
        from management_common.directory import dependencies as deps
        from .directory.identity_lifecycle import _initial_registration
        if not connection.in_transaction:
            raise RuntimeError('Identity registration requires an owner transaction')
        deps.require_ready(connection)
        protection = _InitialIdentityRegistration(self, connection)
        deps.validate_initial_registration(connection, protection=protection)
        try:
            with _initial_registration(protection):
                yield
                row = connection.execute(f'SELECT completed FROM {self.table} WHERE operation_id=%s',
                                         (self.key,)).fetchone()
                if not row or not row['completed']:
                    raise RuntimeError('Identity registration must complete in its owner transaction')
        finally:
            protection.active = False

    @contextmanager
    def registration(self, connection):
        """Enlist completion, reservation release and scope in the owner transaction."""
        if not self._active:
            raise RuntimeError('Creation requires an active preparation lease')
        self._assert_scope_open(connection)
        self.assert_owned(connection)
        self.queue.lock(connection)
        self._check_identity(connection)
        if self.workspace_dependencies is not None:
            self.assert_workspace_dependencies((), connection=connection)
        if self.completed:
            raise RuntimeError('Completed creation must read its existing owner')
        for artifact in self.artifacts:
            path = cleanup_path(artifact['path'])
            self.queue.assert_available(path, connection=connection, operation_id=self.key)
            _assert_identity(path, artifact.get('identity'))
        self.queue.release(self.key, connection=connection)
        for artifact in self.artifacts:
            if artifact.get('stage_operation'):
                self.queue.release(artifact['stage_operation'], connection=connection)
        yield
        self.assert_owned(connection)
        self._complete_registration(connection)
        if self.scope_id:
            connection.execute(f'INSERT INTO "{self.lifecycle.db.schema}".allocations(resource_id,scope_id) '
                               'VALUES (%s,%s) ON CONFLICT DO NOTHING', (self.resource_id, self.scope_id))
        connection.execute(f'UPDATE {self.table} SET completed=TRUE WHERE operation_id=%s', (self.key,))


class _InitialIdentityRegistration:
    """Private owner proof; common only consumes the verified claim contract."""
    def __init__(self, creation, connection):
        self.creation, self.connection = creation, connection
        self.transaction = connection.execute('SELECT pg_current_xact_id()::text').fetchone()[0]
        self.writer = getattr(creation, 'writer', None)
        self.active = True

    def assert_directory(self, root):
        # A descendant identity must not register an alias through a symlink
        # inside an otherwise correctly owned/materialized creation artifact.
        _assert_identity(root, _identity(root))

    def assert_valid(self, connection):
        if (not self.active or connection is not self.connection or not connection.in_transaction
                or connection.execute('SELECT pg_current_xact_id()::text').fetchone()[0] != self.transaction):
            raise RuntimeError('Identity registration protection belongs to another transaction')
        creation = self.creation
        if self.writer is None or getattr(creation, 'writer', None) is not self.writer:
            raise RuntimeError('Creation execution ownership lost')
        creation._assert_scope_open(connection)
        creation.assert_owned(connection)
        row = connection.execute(f'SELECT resource_id,completed,aborted,artifacts FROM {creation.table} '
                                 'WHERE operation_id=%s', (creation.key,)).fetchone()
        if not row or row['resource_id'] != creation.resource_id or row['completed'] or row['aborted']:
            raise RuntimeError('Initial identity registration requires an unfinished creation')
        roots = []
        for artifact in row['artifacts']:
            if artifact['kind'] not in {'directory', 'existing_directory'} or not artifact.get('ready'):
                raise RuntimeError('Identity registration requires materialized directory artifacts')
            path = cleanup_path(artifact['path'])
            _assert_identity(path, artifact.get('identity'))
            roots.append(path)
        if not roots:
            raise RuntimeError('Identity registration has no directory claim')
        return creation.key, tuple(roots), self.transaction


def finish_scope_creations(scope_id):
    """Terminate a sealed scope's intents, then remove only proven artifacts.

    This includes unknown stages left by a subsequently completed creation.
    Society's request snapshots do not own filesystem effects and need no
    reverse dependency here. The original scope fence also blocks their retry.
    """
    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if not scope or scope['state'] not in {'closing', 'complete'}:
        raise ValueError('Creation cleanup requires a closing lifecycle')
    return _finish_creations(scope_id=scope_id)


def finish_instance_creations():
    """Finish all file intents after the installer has stopped every client."""
    return _finish_creations()


def finish_deleted_creations():
    """Retry aborted effects and effects whose object or explicit parent was deleted.

    The original Creation lease fences an active initializer. Deletion records are
    committed before cleanup, and retries retain every unproven inode claim.
    """
    return _finish_creations(deleted_only=True)


def _finish_creations(*, scope_id=None, deleted_only=False, operation_keys=None, unregister=None, validate=None,
                     skip_completed=False, raise_cleanup_errors=False,
                     synchronous_completion: SynchronousCompletionVerifier | None = None):
    db = portal_database(schema='directory_lifecycle')
    table = f'"{db.schema}".resource_creations'
    queue = get_directory_cleanup_store()
    with db.read() as conn:
        if conn.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
            return []
        filters, values = ['NOT cleanup_complete'], []
        if scope_id is not None:
            filters.append('scope_id=%s')
            values.append(scope_id)
        if operation_keys is not None:
            filters.append('operation_id=ANY(%s)')
            values.append(sorted(operation_keys))
        rows = conn.execute(
            f'SELECT operation_id,resource_id,payload,aborted FROM {table} WHERE ' + ' AND '.join(filters),
            tuple(values)).fetchall()
        if deleted_only:
            from .directory.registrations import is_deleted
            rows = [row for row in rows if row['aborted'] or is_deleted(row['resource_id'], connection=conn)
                    or (row['payload'].get('parent_id')
                        and is_deleted(row['payload']['parent_id'], connection=conn))]
        keys = [row['operation_id'] for row in rows]
    errors = []
    for key in keys:
        try:
            with _creation_writer(db, key, cleanup=True) as writer, ExitStack() as completion_scope:
                # Commit the deletion record before cleaning up creation artifacts.
                with db.transaction() as conn:
                    stored = conn.execute(f'SELECT * FROM {table} WHERE operation_id=%s FOR UPDATE', (key,)).fetchone()
                    if stored is None:
                        # A name-reuse transition may archive a completed intent
                        # after this worker took its snapshot. Never follow its
                        # resource_id to the replacement instance.
                        continue
                    row = dict(stored)
                    if skip_completed and (row['completed'] or row['cleanup_complete']):
                        continue
                    if validate is not None:
                        validate(row, conn)
                    if row['cleanup_complete']:
                        continue
                    assert_creation_authority()
                    if (row['completed'] and not row['aborted'] and unregister is None
                            and not any(a.get('unproven_stages') for a in row['artifacts'])):
                        # Registration already released these reservations and
                        # transferred the published files to their domain owner.
                        # Only this journal's bookkeeping remains. Do not claim
                        # or end a writer, touch files, or unregister identities.
                        conn.execute(f'UPDATE {table} SET cleanup_complete=TRUE WHERE operation_id=%s', (key,))
                        continue
                    completion = None
                    if (synchronous_completion is not None and row['artifacts']
                            and all('writer' not in a for a in row['artifacts'])):
                        completion = completion_scope.enter_context(synchronous_completion(row, conn))
                    writer.claim(row['artifacts'], conn, completion=completion)
                    writer.check(conn)
                    if unregister is not None and not row['aborted']:
                        queue.lock(conn)
                        # Registration released the original reservation. Take it
                        # back before unregistering; no path-only worker may race
                        # this owner's recorded inode claims.
                        def retain(path, **kwargs):
                            from management_common.directory.paths import contains
                            if not any(contains(cleanup_path(a['path']), path) for a in row['artifacts']):
                                raise ValueError('Unregistration escaped Creation artifacts')
                        for artifact in row['artifacts']:
                            queue.reserve(cleanup_path(artifact['path']), operation_id=key,
                                          purpose='resource_creation', connection=conn)
                        unregister(row, conn, retain)
                        writer.check(conn)
                    if not row['completed'] or unregister is not None:
                        row['aborted'] = True
                        conn.execute(f'UPDATE {table} SET aborted=TRUE WHERE operation_id=%s', (key,))
                with db.transaction() as conn:
                    writer.check(conn)
                    queue.lock(conn)
                    for artifact in row['artifacts']:
                        writer.check(conn)
                        if ((not row['completed'] or row['aborted'])
                                and (artifact['kind'] != 'existing_directory' or row['completed'])):
                            if artifact.get('git_dependency'):
                                from .creation_git import GitWorktreeCreation
                                def save_artifacts():
                                    writer.check(conn)
                                    conn.execute(f'UPDATE {table} SET artifacts=%s WHERE operation_id=%s',
                                                 (json.dumps(row['artifacts']), key))
                                GitWorktreeCreation(artifact, save_artifacts, key, check=lambda: writer.check(conn)).cleanup()
                            writer.check(conn)
                            _remove_owned(cleanup_path(artifact['path']), artifact.get('identity'))
                            if artifact.get('stage'):
                                writer.check(conn)
                                _remove_owned(cleanup_path(artifact['stage']), artifact.get('identity'))
                        for stage in artifact.get('unproven_stages', []):
                            writer.check(conn)
                            _remove_owned(cleanup_path(stage['path']), None)
                            queue.release(stage['operation_id'], connection=conn)
                        if artifact.get('stage_operation'):
                            queue.release(artifact['stage_operation'], connection=conn)
                    writer.check(conn)
                    queue.release(key, connection=conn)
                    conn.execute(f'UPDATE {table} SET cleanup_complete=TRUE WHERE operation_id=%s', (key,))
        except Exception as error:
            if raise_cleanup_errors:
                raise
            errors.append(f"{key}: {error}")
    return errors


def finish_unregistered_creation(key, *, cancel=None):
    """Abort only an unregistered instance, under its native and journal leases."""
    from management_common.directory import dependencies
    from management_common.directory.paths import DirectoryComparison

    def validate(row, conn):
        queue = get_directory_cleanup_store()
        queue.lock(conn)
        dependencies.require_ready(conn)
        if not row['artifacts'] or not row['artifacts'][0].get('writer'):
            raise ValueError('Expired creation lacks original writer evidence')
        claims = [(key, a['path']) for a in row['artifacts']]
        for artifact in row['artifacts']:
            if artifact.get('stage_operation'):
                claims.append((artifact['stage_operation'], artifact['stage']))
            claims.extend((a['operation_id'], a['path']) for a in artifact.get('unproven_stages', ()))
        comparison = DirectoryComparison()
        owned = set(claims)
        for operation, location in claims:
            path = cleanup_path(location)
            found = False
            for dep in dependencies.overlaps(conn, path, comparison=comparison):
                pair = (dep['object_id'], dep['location'])
                if dep['kind'] == 'reservation' and pair in owned:
                    found |= pair == (operation, location)
                    continue
                if dep['disposition'] == 'claim' or dep['kind'] == 'cleanup' or comparison.contains(
                        path, cleanup_path(dep['location'])):
                    raise ValueError('Expired creation overlaps another directory owner')
            if not found:
                raise ValueError('Expired creation lacks its original directory reservation')
        if cancel is not None:
            cancel(row, conn)

    _finish_creations(operation_keys={key}, validate=validate, skip_completed=True, raise_cleanup_errors=True)


def abort_creations(*, actor, operation_ids, unregister):
    """Terminate selected intents under their leases, then retry proven effects.

    The domain unregisters its identities in the abort transaction. This owner
    keeps reservations until every artifact and dependency is removed.
    """
    keys = {'resource-create:' + hashlib.sha256((actor + '\0' + operation).encode()).hexdigest()
            for operation in operation_ids}
    errors = _finish_creations(operation_keys=keys, unregister=unregister)
    if errors:
        raise RuntimeError('Creation cleanup pending: ' + '; '.join(errors))


def get_resource_creation(resource_id):
    """Read the journal by allocated identity, without reconstructing its caller."""
    db = portal_database(schema='directory_lifecycle')
    with db.read() as conn:
        if conn.execute("SELECT to_regclass('resource_creations')").fetchone()[0] is None:
            raise KeyError(resource_id)
        row = conn.execute('SELECT * FROM resource_creations WHERE resource_id=%s',
                           (resource_id,)).fetchone()
    if row is None:
        raise KeyError(resource_id)
    return dict(row)


def cancel_resource_creation(resource_id, *, validate, record_cancellation,
                             synchronous_completion: SynchronousCompletionVerifier | None = None):
    """A domain delegates cancellation; all writer/inode effects stay here.

    validate runs again under the ordinary creation writer lock. The internal
    domain verifier may attest missing legacy metadata only, under that row lock.
    Existing writer evidence, completed registration and native admission remain
    mandatory. This callback is never exposed as caller-authored proof or a flag.
    Domain cancellation and the aborted flag commit before acquiring cleanup
    authority. Missing writer proof keeps cleanup pending, never authorization.
    """
    row = get_resource_creation(resource_id)
    def unfinished(current, connection):
        if current['completed']:
            raise ValueError('Registered creation cannot be cancelled')
        validate(current, connection)
    db = portal_database(schema='directory_lifecycle')
    with db.transaction() as conn:
        current = dict(conn.execute('SELECT * FROM resource_creations WHERE operation_id=%s FOR UPDATE',
                                   (row['operation_id'],)).fetchone())
        unfinished(current, conn)
        if not current['aborted']:
            record_cancellation(current, conn)
            conn.execute('UPDATE resource_creations SET aborted=TRUE WHERE operation_id=%s',
                         (row['operation_id'],))
    errors = _finish_creations(operation_keys={row['operation_id']},
        validate=unfinished,
        synchronous_completion=synchronous_completion)
    current = get_resource_creation(resource_id)
    return dict(resource_id=resource_id, cancelled=current['aborted'],
                cleanup_complete=current['cleanup_complete'], errors=errors)


def resource_creation_status(row):
    """Public observation, never an admission grant; cancellation checks again."""
    writer = row['artifacts'][0].get('writer', {}) if row['artifacts'] else {}
    return dict(resource_id=row['resource_id'], completed=row['completed'],
        cancelled=row['aborted'], cleanup_complete=row['cleanup_complete'],
        writer_evidence=('missing' if not writer else
                         'ended' if writer.get('ended') is True else 'requires_quiescence_check'))
