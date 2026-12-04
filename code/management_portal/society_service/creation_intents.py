"""Society's frozen creation request; filesystem ownership belongs to Creation."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.resource.lifecycle import current_lifecycle
from management_portal.resources.creation import creation_operation_id, delegated_creation_expiry

_DIRECTORY_CREATION = ContextVar('society_directory_creation', default='')
WORKSPACE_INTENT_KINDS = (
    'resident', 'create_resident_full_context_fork', 'create_resident_compacted_context_fork',
    'create_resident_fork_from_message', 'create_resident_context_fork',
)


FORK_KINDS = frozenset(WORKSPACE_INTENT_KINDS) - {'resident'}
FORK_TASK = 'resource-fork-creation'
LINEAGE_TASK = 'resource-lineage-creation'


def pending_resident_workspace_intents(connection):
    from management_common.portal.database import _database_schema

    table = f'"{_database_schema("directory_lifecycle")}".society_creation_intents'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        return ()
    return connection.execute(
        f"SELECT operation_id,request,scope_id,"
        "jsonb_build_object("
        "'resident_id',snapshot#>'{record,resident_id}',"
        "'created_by',snapshot#>'{record,created_by}',"
        "'workspace_bindings',snapshot#>'{record,workspace_bindings}',"
        "'workspace_path',snapshot#>'{record,workspace_path}',"
        "'lineage_id',snapshot#>'{record,lineage_id}',"
        f"'project_id',snapshot#>'{{record,project_id}}') AS record FROM {table} "
        "WHERE split_part(operation_id, ':', 1)=ANY(%s) "
        "AND snapshot->'completed' IS DISTINCT FROM 'true'::jsonb "
        "AND snapshot->'workspace_preclaim_failed' IS DISTINCT FROM 'true'::jsonb "
        "AND NOT (snapshot ? 'cancellation')",
        (list(WORKSPACE_INTENT_KINDS),),
    ).fetchall()


def current_directory_creation():
    return _DIRECTORY_CREATION.get()


@contextmanager
def directory_creation_scope(operation_id):
    token = _DIRECTORY_CREATION.set(operation_id)
    try:
        yield
    finally:
        _DIRECTORY_CREATION.reset(token)


def initialize_society_creation_schema(connection, schema):
    """Fresh-schema DDL, also exposed for the parent's offline migration."""
    connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (schema + ':society-creation:init',))
    connection.execute(f'''CREATE TABLE IF NOT EXISTS "{schema}".society_creation_intents (
        operation_id TEXT PRIMARY KEY, request JSONB NOT NULL,
        scope_id TEXT NOT NULL, snapshot JSONB NOT NULL
    )''')
    connection.execute(f'ALTER TABLE "{schema}".society_creation_intents ADD COLUMN IF NOT EXISTS '
                       'created_at TIMESTAMPTZ NOT NULL DEFAULT now()')


def operation_identity(explicit=''):
    from management_portal.hatg.kernel import current_instruction_id
    return creation_operation_id(explicit or current_instruction_id())


class CreationIntent:
    def __init__(self, kind, actor, request, operation_id=''):
        from management_common.portal.database import portal_database
        self.db = portal_database(schema='directory_lifecycle')
        self.table = f'"{self.db.schema}".society_creation_intents'
        invocation_operation = operation_identity()
        self.source_operation_id = operation_id or invocation_operation
        self.instruction_id = invocation_operation if invocation_operation.startswith('inst_') else ''
        self.key = kind + ':' + hashlib.sha256((actor + '\0' + self.source_operation_id).encode()).hexdigest()
        self.actor = actor
        self.request = request

    @contextmanager
    def open(self, allocate):
        lock = int.from_bytes(hashlib.sha256(self.key.encode()).digest()[:8], 'big', signed=True)
        with self.db.advisory_lock(lock):
            with self.db.read() as conn:
                row = conn.execute('SELECT * FROM society_creation_intents WHERE operation_id=%s', (self.key,)).fetchone()
            if row:
                if row['request'] != self.request:
                    raise ValueError('Creation operation ID was already used with different arguments')
                self.snapshot = row['snapshot']
                if self.snapshot.get('expiry_review'):
                    raise ValueError('Creation ownership requires review')
                if self.snapshot.get('cancellation') or self.snapshot.get('cancellation_requested'):
                    raise ValueError('Creation operation was cancelled')
                if not self.snapshot.get('completed') and row['scope_id'] != current_lifecycle():
                    raise ValueError('Unfinished creation belongs to another resource lifecycle')
                if self.snapshot.pop('workspace_preclaim_failed', False):
                    self.save()
            else:
                self.snapshot = allocate()
                def insert(connection):
                    self._lock_workspace_dependencies(connection)
                    connection.execute(
                        'INSERT INTO society_creation_intents(operation_id,request,scope_id,snapshot) VALUES (%s,%s::jsonb,%s,%s::jsonb)',
                        (self.key, json.dumps(self.request), current_lifecycle(), json.dumps(self.snapshot)),
                    )
                    kind = self.key.partition(':')[0]
                    if kind in FORK_KINDS or (kind == 'lineage' and not current_lifecycle()):
                        from management_portal.resources.lifecycle_tasks import enqueue_deadline
                        task_kind, subject_field = ((LINEAGE_TASK, 'lineage_id') if kind == 'lineage'
                                                    else (FORK_TASK, 'resident_id'))
                        enqueue_deadline(connection, task_kind, self.key,
                                         subject=self.snapshot.get(subject_field) or "", actor=self.actor)
                self.db.write(insert)
            try:
                # A plain Resident has its own registration_abort outbox. A
                # Fork or Lineage uses the frozen request deadline above.
                with delegated_creation_expiry(self.key):
                    yield self
            except Exception as original:
                if self.key.partition(':')[0] in FORK_KINDS:
                    # Read the committed journal after the owner's transaction
                    # unwinds. A failed COMMIT acknowledgement alone proves nothing.
                    try:
                        self.refresh()
                        if not self.snapshot.get('completed') and self.snapshot.get('record'):
                            _cancel_unregistered_identity(self, 'registration_failed', require_creation=True)
                    except Exception as cleanup_error:
                        original.add_note('Fork cleanup is pending on its durable deadline task: '
                                          + type(cleanup_error).__name__)
                if self.key.partition(':')[0] in WORKSPACE_INTENT_KINDS and not self.snapshot.get('record'):
                    # Rejection before freezing any Resident may be retried.
                    # An admitted request with a frozen record stays visible.
                    self.snapshot['workspace_preclaim_failed'] = True
                    self.save()
                raise

    def save(self):
        self.db.write(self._save_open)

    def refresh(self):
        """Discard in-memory completion from a rolled-back registration transaction."""
        with self.db.read() as connection:
            row = connection.execute(f'SELECT snapshot FROM {self.table} WHERE operation_id=%s',
                                     (self.key,)).fetchone()
        if row is None:
            raise KeyError(self.key)
        self.snapshot = row['snapshot']

    def _save_open(self, connection):
        self._lock_workspace_dependencies(connection)
        cursor = connection.execute(
            f"UPDATE {self.table} SET snapshot=%s::jsonb WHERE operation_id=%s AND NOT (snapshot ? 'cancellation')",
            (json.dumps(self.snapshot), self.key))
        if cursor.rowcount != 1:
            raise ValueError('Creation operation was cancelled or removed')

    def _lock_workspace_dependencies(self, connection):
        if self.key.partition(':')[0] in WORKSPACE_INTENT_KINDS:
            get_directory_cleanup_store().lock(connection)

    def complete(self, connection):
        self.snapshot['completed'] = True
        self._save_open(connection)


@contextmanager
def resident_creation_intent(resource_id):
    """Lock the frozen allocation with the same key used by creation/recovery."""
    from management_common.portal.database import portal_database
    db = portal_database(schema='directory_lifecycle')
    with db.read() as conn:
        if conn.execute("SELECT to_regclass('society_creation_intents')").fetchone()[0] is None:
            raise KeyError(resource_id)
        rows = conn.execute("SELECT operation_id FROM society_creation_intents "
            "WHERE snapshot->'record'->>'resident_id'=%s", (resource_id,)).fetchall()
    if len(rows) != 1:
        raise ValueError('Creation requires one unambiguous frozen Resident intent')
    key = rows[0]['operation_id']
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
    with db.advisory_lock(lock):
        with db.read() as conn:
            row = conn.execute('SELECT * FROM society_creation_intents WHERE operation_id=%s', (key,)).fetchone()
        intent = CreationIntent.__new__(CreationIntent)
        intent.db, intent.key = db, key
        intent.table = f'"{db.schema}".society_creation_intents'
        intent.request, intent.snapshot = row['request'], row['snapshot']
        yield intent


def record_intent_cancellation(intent, actor, connection, *, reason=None):
    from management_common.clock import utc_now_iso
    disposition = {'actor': actor} if actor else {'source': 'creation_lifecycle', 'reason': reason}
    intent.snapshot['cancellation'] = {**disposition, 'at': utc_now_iso()}
    connection.execute(f'UPDATE {intent.table} SET snapshot=%s::jsonb WHERE operation_id=%s',
                       (json.dumps(intent.snapshot), intent.key))


def _cancel_unregistered_identity(intent, reason, *, require_creation=False):
    """Caller holds the same frozen request lock as the original Fork."""
    from management_portal.resources.creation import creation_operation_key, finish_unregistered_creation
    from management_common.portal.database import _database_schema
    snapshot = intent.snapshot
    if snapshot.get('completed'):
        return
    lineage = intent.key.startswith('lineage:')
    field = 'lineage_id' if lineage else 'resident_id'
    owner_table = 'lineages' if lineage else 'residents'
    rid = snapshot[field]
    record = snapshot.get('lineage' if lineage else 'record') or {}
    if record and record.get(field) != rid:
        raise ValueError('Allocation conflicts with its frozen record')
    with intent.db.transaction() as conn:
        if conn.execute(f'SELECT 1 FROM "{_database_schema("society")}".{owner_table} WHERE {field}=%s',
                        (rid,)).fetchone():
            raise ValueError('Unfinished request already has a registered identity')
        row = conn.execute('SELECT actor,operation_id,completed,cleanup_complete,aborted FROM resource_creations '
                           'WHERE resource_id=%s', (rid,)).fetchone()
        if not row:
            if not require_creation and not snapshot.get('cancellation'):
                record_intent_cancellation(intent, None, conn, reason=reason)
            return
        creator = row['actor'] if lineage else record.get('created_by')
        key = creation_operation_key(creator, intent.key) if creator else None
        if row['operation_id'] != key or row['completed']:
            raise ValueError('Fork registration and resource journal disagree')
        if row['aborted'] and row['cleanup_complete']:
            if not snapshot.get('cancellation'):
                record_intent_cancellation(intent, None, conn, reason=reason)
            return

    def cancel(current, conn):
        if (current['resource_id'] != rid or current['actor'] != creator
                or current['payload'] != intent.request):
            raise ValueError('Fork creation ownership changed')
        if not snapshot.get('cancellation'):
            record_intent_cancellation(intent, None, conn, reason=reason)

    finish_unregistered_creation(key, cancel=cancel)


def check_creation_deadline(key, payload):
    from management_common.portal.database import portal_database
    with portal_database(schema='directory_lifecycle').read() as conn:
        row = conn.execute('SELECT snapshot FROM society_creation_intents WHERE operation_id=%s', (key,)).fetchone()
        if not row or row['snapshot'].get('completed') or row['snapshot'].get('expiry_review'):
            return None
        if row['snapshot'].get('cancellation'):
            outstanding = conn.execute('SELECT 1 FROM resource_creations WHERE resource_id=%s AND NOT cleanup_complete',
                                       (row['snapshot'].get('resident_id') or row['snapshot']['lineage_id'],)).fetchone()
            if not outstanding:
                return None
    return 300


def expire_creation_deadline(key, payload, reason):
    from management_common.portal.database import portal_database
    db = portal_database(schema='directory_lifecycle')
    if key.partition(':')[0] not in FORK_KINDS | {'lineage'}:
        raise ValueError('Expected a frozen Fork or Lineage request')
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
    with db.advisory_lock(lock, blocking=False) as acquired:
        if not acquired:
            raise RuntimeError('Fork writer is active')
        with db.read() as conn:
            row = conn.execute('SELECT request,snapshot FROM society_creation_intents WHERE operation_id=%s',
                               (key,)).fetchone()
        if row and not (row['snapshot'].get('completed') or row['snapshot'].get('expiry_review')):
            intent = CreationIntent.__new__(CreationIntent)
            intent.db, intent.key = db, key
            intent.table = f'"{db.schema}".society_creation_intents'
            intent.request, intent.snapshot = row['request'], row['snapshot']
            try:
                _cancel_unregistered_identity(intent, reason)
            except (ValueError, FileExistsError) as exc:
                # Preserve the existing claims and expose an operator-owned
                # terminal outcome when durable ownership cannot be established.
                with db.transaction() as conn:
                    conn.execute(f"UPDATE {intent.table} SET snapshot = snapshot || %s::jsonb "
                                 "WHERE operation_id=%s", (json.dumps({'expiry_review': type(exc).__name__}), key))


def register_handlers():
    from management_portal.resources.business_tasks import register
    register(FORK_TASK, check_creation_deadline, expire_creation_deadline)
    register(LINEAGE_TASK, check_creation_deadline, expire_creation_deadline)
