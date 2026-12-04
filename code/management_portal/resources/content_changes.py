from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import stat
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timezone

from management_common.filesystem_paths import filesystem_path
from management_common.execution.association import current_execution_id
from management_common.portal.database import portal_database
from .service_ports import service_ports
from .content_change_storage import LAYOUT, install


_CAPTURE = ContextVar("resource_content_changes", default=None)
LOGGER = logging.getLogger(__name__)


class ContentChangeStore:
    """Immutable, execution-scoped snapshots supplied by the writing domain."""

    def __init__(self):
        self.database = portal_database(schema="resource_registry", transaction_owner="resource_content_changes")

    def install(self):
        install(self.database)
        from .content_retention import install as install_retention
        install_retention(self.database)
        with self.database.install_schema() as conn:
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {self.pending} (
                change_id text PRIMARY KEY, resource_id text NOT NULL, change jsonb NOT NULL,
                file_identity jsonb NOT NULL, admitted_at timestamptz NOT NULL DEFAULT clock_timestamp(), error text)""")
            conn.execute(f'CREATE INDEX IF NOT EXISTS file_changes_pending_resource ON {self.pending}'
                         '(resource_id) WHERE error IS NULL')

    @property
    def pending(self):
        return f'"{self.database.schema}".file_change_intents'

    def append(self, execution_id, actor, change, *, connection=None):
        with nullcontext(connection) if connection is not None else self.database.transaction() as conn:
            LAYOUT.gate(conn)
            table = LAYOUT.address(conn)
            conn.execute(f'INSERT INTO {table}(change_id,execution_id,actor,payload) VALUES (%s,%s,%s,%s)',
                         (change["change_id"], execution_id, actor, json.dumps(change, ensure_ascii=False)))
            from .content_retention import recorded
            recorded(conn, table, change)

    def for_execution(self, execution_id, actor):
        with LAYOUT.connection(self.database) as (db, table):
            rows = db.execute(
                f'SELECT payload FROM {table} WHERE execution_id=%s AND actor=%s ORDER BY ordinal',
                (execution_id, actor),
            ).fetchall()
        return [row[0] for row in rows]

    def for_changes(self, change_ids):
        """Internal evidence lookup by immutable unique IDs; does not grant receipt access."""
        with LAYOUT.connection(self.database) as (db, table):
            rows = db.execute(
                f'SELECT ordinal, change_id, execution_id, actor, payload FROM {table} '
                'WHERE change_id = ANY(%s)', (change_ids,),
            ).fetchall()
        by_id = {row["change_id"]: {
            **{key: row[key] for key in ("ordinal", "change_id", "execution_id", "actor")},
            "change": row["payload"],
        } for row in rows}
        return [by_id[value] for value in change_ids if value in by_id]


    def protect_validated_recovery(self, change_ids, validate):
        """Validate locked immutable evidence, then commit pins before file writes.

        Only the actual Knowledge consumer supplies the scope/chain validator.
        Ordinary lookup stays read-only and returns existing rows in input order.
        Missing evidence is reported by that consumer with its existing error.
        """
        import psycopg
        from .content_retention import protect_references
        # An independent connection owns this commit. A nested store lookup in a
        # validator cannot accidentally commit the locked evidence transaction.
        with psycopg.connect(self.database.dsn) as db:
            LAYOUT.gate(db)
            table = LAYOUT.address(db)
            rows = db.execute(
                f'SELECT ordinal, change_id, execution_id, actor, payload FROM {table} '
                'WHERE change_id = ANY(%s) ORDER BY change_id FOR KEY SHARE',
                (change_ids,),
            ).fetchall()
            by_id = {row[1]: {
                "ordinal": row[0], "change_id": row[1], "execution_id": row[2],
                "actor": row[3], "change": row[4],
            } for row in rows}
            result = validate([by_id[value] for value in change_ids if value in by_id])
            protect_references(db, table, change_ids, 'knowledge-recovery')
        return result


@contextmanager
def capture_content_changes(*, actor, resource_id):
    execution_id = current_execution_id()
    capture = None
    if execution_id:
        snapshot = service_ports().execution_status(execution_id, include_events=False, include_result=False)
        if (snapshot.get("request") or {}).get("agent_id") != actor:
            capture = {"recorded": 0, "errors": 0, "unconfirmed_reason": "execution_actor_mismatch"}
        elif snapshot.get("status") != "running":
            capture = {"recorded": 0, "errors": 0, "unconfirmed_reason": "execution_not_running"}
        else:
            capture = {"store": ContentChangeStore(), "actor": actor,
                       "execution_id": execution_id, "resource_id": resource_id,
                       "recorded": 0, "errors": 0}
    token = _CAPTURE.set(capture if capture and not capture.get("unconfirmed_reason") else None)
    try:
        yield capture
    finally:
        _CAPTURE.reset(token)


def record_text_change(address, path, before, after, *, before_version=None, after_version=None,
                       version_recovery_change_ids=None, connection=None):
    """Enlist a receipt in its owner transaction or a staged filesystem publication."""
    capture = _CAPTURE.get()
    if capture is None or before == after:
        return
    if str(address).partition("/")[0] != capture["resource_id"]:
        raise ValueError("Changed content must belong to the captured resource")
    def snapshot(text, version):
        return {"text": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "version": copy.deepcopy(version or {})}
    change = {"schema": "tfi.resource-content-change.v1",
              "change_id": uuid.uuid4().hex, "resource_id": capture["resource_id"],
              "address": str(address), "path": str(path),
              "execution_id": capture["execution_id"], "actor": capture["actor"],
              "created_at": datetime.now(timezone.utc).isoformat(),
              "before": snapshot(before, before_version), "after": snapshot(after, after_version)}
    if version_recovery_change_ids is not None:
        change["version_recovery_change_ids"] = list(version_recovery_change_ids)
    batch = _FILE_BATCH.get()
    if batch is not None:
        batch[str(path)] = change
        return
    if connection is None:
        capture["store"].append(capture["execution_id"], capture["actor"], change)
    else:
        capture["store"].append(capture["execution_id"], capture["actor"], change, connection=connection)
    capture["recorded"] += 1


_FILE_BATCH = ContextVar("resource_file_change_batch", default=None)
FILE_TASK = "resource-file-change"


def _file_lock(store, resource_id, *, blocking=True):
    key = hashlib.sha256(('resource-file-publication:' + store.database.schema + ':' + resource_id).encode()).digest()
    return store.database.advisory_lock(int.from_bytes(key[:8], 'big', signed=True), blocking=blocking)


def _published(change, identity):
    path = filesystem_path(change['path'])
    if any(parent.is_symlink() for parent in path.parents):
        return False
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(st.st_mode) or [st.st_dev, st.st_ino, st.st_size] != identity:
        return False
    with path.open('rb') as stream:
        current = os.fstat(stream.fileno())
        if (st.st_dev, st.st_ino) != (current.st_dev, current.st_ino):
            return False
        # Compare the exact bytes written by the text stream on this host.
        data = change['after']['text'].replace('\n', os.linesep).encode('utf-8')
        return stream.read(len(data) + 1) == data


def _settle_files(store, resource_id, *, expired_change=None):
    """Caller excludes every publisher for this identity. Recovery never writes a file."""
    recorded = 0
    with store.database.transaction() as conn:
        rows = conn.execute(f'SELECT change,file_identity FROM {store.pending} '
                            'WHERE resource_id=%s AND error IS NULL ORDER BY admitted_at,change_id FOR UPDATE',
                            (resource_id,)).fetchall()
        for row in rows:
            change = row['change']
            try:
                published = _published(change, row['file_identity'])
            except OSError:
                if change['change_id'] != expired_change:
                    raise
                published = False
            if published:
                store.append(change['execution_id'], change['actor'], change, connection=conn)
                recorded += 1
                conn.execute(f'DELETE FROM {store.pending} WHERE change_id=%s', (change['change_id'],))
            else:
                conn.execute(f'UPDATE {store.pending} SET error=%s WHERE change_id=%s',
                             ('Prepared file publication not established', change['change_id']))
    return recorded


def settle_before_path_change(resource_id):
    """The domain already holds its move/delete lock on this resource."""
    store = ContentChangeStore()
    with _file_lock(store, resource_id):
        _settle_files(store, resource_id)


@contextmanager
def file_change_batch(resource_id):
    """Settle the previous writer before replacing its inode, including writes outside an execution."""
    store = ContentChangeStore()
    with _file_lock(store, resource_id):
        _settle_files(store, resource_id)
        batch = {}
        token = _FILE_BATCH.set(batch)
        try:
            yield
        finally:
            _FILE_BATCH.reset(token)
            if batch:
                try:
                    _CAPTURE.get()['recorded'] += _settle_files(store, resource_id)
                except Exception:
                    # Every publication already has its durable receipt and recovery task.
                    _CAPTURE.get()['errors'] += 1
                    LOGGER.exception("File receipt awaiting durable recovery for %s", resource_id)


def publish_staged_file(temporary, path, *, exclusive=False):
    """Store the immutable receipt and exact staged inode before publishing bytes."""
    batch = _FILE_BATCH.get()
    change = batch.get(str(path)) if batch is not None else None
    stage = filesystem_path(temporary)
    if change is not None:
        from .lifecycle_tasks import enqueue_deadline
        store = _CAPTURE.get()['store']
        st = stage.stat()
        with store.database.transaction() as conn:
            conn.execute(f'INSERT INTO {store.pending}(change_id,resource_id,change,file_identity) '
                         'VALUES (%s,%s,%s,%s)', (change['change_id'], change['resource_id'],
                         json.dumps(change), json.dumps([st.st_dev, st.st_ino, st.st_size])))
            enqueue_deadline(conn, FILE_TASK, change['change_id'])
    if exclusive:
        from management_common.directory.paths import rename_directory_no_replace
        rename_directory_no_replace(temporary, path)
    else:
        os.replace(stage, filesystem_path(path))


def _reconcile(change_id, *, expired=False):
    store = ContentChangeStore()
    with store.database.read() as conn:
        row = conn.execute(f'SELECT resource_id FROM {store.pending} WHERE change_id=%s AND error IS NULL',
                           (change_id,)).fetchone()
    if row:
        with _file_lock(store, row[0], blocking=False) as held:
            if not held:
                return 5
            _settle_files(store, row[0], expired_change=change_id if expired else None)
    return None


def reconcile_file(change_id, payload):
    return _reconcile(change_id)


def expire_file(change_id, payload, reason):
    if _reconcile(change_id, expired=True):
        raise RuntimeError('File publisher is still active')


def register_handlers():
    from .business_tasks import register
    register(FILE_TASK, reconcile_file, expire_file)
