"""Society's frozen creation request; filesystem ownership belongs to Creation."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from datetime import datetime, timezone

from management_common.portal.database import _database_schema
from management_common.tasks import store
from management_portal.resources.creation import creation_operation_key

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


RESIDENT_TASK = 'resource-creation'
KINDS = (RESIDENT_TASK, FORK_TASK, LINEAGE_TASK)
FROZEN_FIELDS = {"resident_id", "lineage_id", "record", "lineage", "runtime_settings"}
def task_kind(key):
    kind = key.partition(':')[0]
    if kind in FORK_KINDS:
        return FORK_TASK
    if kind == 'lineage':
        return LINEAGE_TASK
    if kind == 'resident':
        return RESIDENT_TASK
    raise ValueError("Unknown Society creation kind")


def subject(snapshot):
    return snapshot.get("resident_id") or (snapshot.get("record") or {}).get("resident_id") or snapshot.get("lineage_id") or ""


def journals():
    return f'"{_database_schema("directory_lifecycle")}".resource_creations'


def tasks():
    return f'{store.schema()}.tasks'


def intent_rows():
    # Before the directory writer has an inode claim, only the admission exists.
    # Terminal replay also survives archival of a completed directory instance.
    return f"""SELECT t.task_id AS operation_id,t.actor,t.payload->'request' AS request,
        t.payload->>'scope_id' AS scope_id,t.payload->>'journal_id' AS journal_id,t.subject,t.kind,t.state,t.deadline_at,t.result_ref->>'allocation_owner' AS allocation_owner,
        (t.payload->'allocation') || coalesce(j.society_checkpoint,
        t.result_ref->'society_checkpoint',t.progress->'society_checkpoint','{{}}'::jsonb) ||
        CASE WHEN t.result_ref ? 'allocation_review' THEN jsonb_build_object('expiry_review',t.result_ref->'allocation_review')
        ELSE '{{}}'::jsonb END AS snapshot
        FROM {tasks()} t LEFT JOIN {journals()} j
        ON j.operation_id=t.payload->>'journal_id' AND j.resource_id=t.subject
        WHERE t.payload ? 'society_creation'"""


def read_intent(c, key):
    return c.execute(intent_rows()+" AND t.kind=%s AND t.task_id=%s", (task_kind(key),key)).fetchone()


def pending_resident_workspace_intents(connection):
    # A failed ownership review can still protect a directory. An expiring task
    # keeps its preclaim until the owner records its disposition.
    return connection.execute(f"""SELECT operation_id,request,scope_id,jsonb_build_object(
        'resident_id',snapshot#>'{{record,resident_id}}','created_by',snapshot#>'{{record,created_by}}',
        'workspace_bindings',snapshot#>'{{record,workspace_bindings}}','workspace_path',snapshot#>'{{record,workspace_path}}',
        'lineage_id',snapshot#>'{{record,lineage_id}}','project_id',snapshot#>'{{record,project_id}}') AS record
        FROM ({intent_rows()} AND t.kind IN (%s,%s) AND (t.state IN ('queued','running','expiring','failed') OR t.result_ref ? 'allocation_owner')) i
        WHERE snapshot->'completed' IS DISTINCT FROM 'true'::jsonb
        AND snapshot->'workspace_preclaim_failed' IS DISTINCT FROM 'true'::jsonb
        AND NOT (snapshot ? 'expiry_review' AND NOT snapshot ? 'record')
        AND NOT snapshot ? 'cancellation'""", (RESIDENT_TASK,FORK_TASK)).fetchall()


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
    from management_portal.resources.creation import initialize_creation_schema
    initialize_creation_schema(connection, schema)


def operation_identity(explicit=''):
    from management_portal.hatg.kernel import current_instruction_id
    return creation_operation_id(explicit or current_instruction_id())


class CreationIntent:
    def __init__(self, kind, actor, request, operation_id=''):
        from management_common.portal.database import portal_database
        self.db = portal_database(schema='directory_lifecycle')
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
                row = read_intent(conn, self.key)
            if row:
                if row['request'] != self.request:
                    raise ValueError('Creation operation ID was already used with different arguments')
                self.snapshot = row['snapshot']
                if row["allocation_owner"] and not self.snapshot.get("completed"):
                    raise ValueError("Registration compensation owns this creation operation")
                if self.snapshot.get('expiry_review'):
                    raise ValueError('Creation ownership requires review')
                if self.snapshot.get('cancellation') or self.snapshot.get('cancellation_requested'):
                    raise ValueError('Creation operation was cancelled')
                if not self.snapshot.get('completed') and row['scope_id'] != current_lifecycle():
                    raise ValueError('Unfinished creation belongs to another resource lifecycle')
                # Preserve the original caller's retry right until its existing deadline.
                # self.key binds this actor and operation, and the request and lifecycle matched above.
                if (row["kind"] == RESIDENT_TASK and row["state"] == "queued" and not row["actor"]
                        and not row["subject"] and row["journal_id"] is None
                        and set(self.snapshot) <= {"workspace_preclaim_failed"}):
                    def resume(connection):
                        self._lock_workspace_dependencies(connection)
                        initial = allocate()
                        rid = subject(initial)
                        if not rid:
                            raise ValueError("Resident allocation returned no identity")
                        journal = creation_operation_key(self.actor, self.key)
                        changed = store.record(connection, RESIDENT_TASK, self.key, subjects=[""],
                            actor="", states=["queued"], unexpired=True, uncancelled=True,
                            values={"actor": self.actor, "subject": rid},
                            merge={"payload": {"journal_id": journal, "allocation": initial}},
                            remove={"progress": [("society_checkpoint",)]})
                        if changed != 1:
                            raise ValueError("Creation operation is no longer available for retry")
                        return read_intent(connection, self.key)
                    row = self.db.write(resume)
                    self.snapshot = row["snapshot"]
                if not self.snapshot.get("completed") and (
                    row["actor"] != self.actor
                    or row["journal_id"] != creation_operation_key(self.actor, self.key)
                    or not row["subject"]
                    or row["subject"] != subject(self.snapshot)
                ):
                    raise ValueError("Creation operation has no confirmed allocation")
                if self.snapshot.pop('workspace_preclaim_failed', False):
                    self.save()
            else:
                def insert(connection):
                    self._lock_workspace_dependencies(connection)
                    self.snapshot = allocate()
                    scope = current_lifecycle()
                    kind = task_kind(self.key)
                    allocation = {k:v for k,v in self.snapshot.items() if k in FROZEN_FIELDS}
                    facts = {"society_creation": True, "request": self.request, "scope_id": scope,
                             "journal_id": creation_operation_key(self.actor,self.key), "allocation": allocation}
                    store.enqueue(connection, kind=kind, task_id=self.key, subject=subject(allocation),
                                  actor=self.actor, payload=facts)
                    if kind == RESIDENT_TASK or (kind == LINEAGE_TASK and scope):
                        store.record(connection, kind, self.key, values={"next_attempt_at": store.DEADLINE}, touch=False)
                    if self.snapshot.keys() - FROZEN_FIELDS:
                        self._save_open(connection)
                self.db.write(insert)
            try:
                # A plain Resident has its own registration_abort outbox. A
                # Fork or Lineage uses the frozen request deadline above.
                with delegated_creation_expiry(self.key):
                    yield self
            except Exception as original:
                from management_common.operation.errors import failure_payload
                from .resident.creation_recovery import terminal_failure
                if self.key.partition(':')[0] in FORK_KINDS and terminal_failure(failure_payload(original)):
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

    def save(self, connection=None):
        if connection is None:
            self.db.write(self._save_open)
        else:
            self._save_open(connection)

    def refresh(self):
        """Discard in-memory completion from a rolled-back registration transaction."""
        with self.db.read() as connection:
            row = read_intent(connection, self.key)
        if row is None:
            raise KeyError(self.key)
        self.snapshot = row['snapshot']

    def _save_open(self, connection):
        self._lock_workspace_dependencies(connection)
        kind = task_kind(self.key)
        row = connection.execute(f"""SELECT t.payload,t.subject,t.state,t.deadline_at,
            coalesce(j.society_checkpoint,t.result_ref->'society_checkpoint',
                     t.progress->'society_checkpoint')->'cancellation' AS cancellation
            FROM {tasks()} t LEFT JOIN {journals()} j ON j.operation_id=t.payload->>'journal_id'
            AND j.resource_id=t.subject WHERE t.kind=%s AND t.task_id=%s
            AND t.payload ? 'society_creation' FOR UPDATE OF t""",
            (kind,self.key)).fetchone()
        if not row:
            raise ValueError('Creation operation was removed')
        if row["cancellation"] and row["cancellation"] != self.snapshot.get("cancellation"):
            raise ValueError('Creation operation was cancelled')
        rid = subject(self.snapshot)
        if row["subject"] and rid != row["subject"]:
            raise ValueError("Creation changed its preallocated identity")
        allocation = dict(row["payload"]["allocation"])
        for k in FROZEN_FIELDS & self.snapshot.keys():
            allocation.setdefault(k,self.snapshot[k])
        checkpoint = {k:v for k,v in self.snapshot.items() if k not in allocation or allocation[k] != v}
        encoded = json.dumps(checkpoint)
        journal = connection.execute(f"""UPDATE {journals()} SET society_checkpoint=%s::jsonb
            WHERE operation_id=%s AND resource_id=%s RETURNING scope_id""",
            (encoded,row["payload"]["journal_id"],rid)).fetchone()
        if journal and journal["scope_id"] != row["payload"]["scope_id"]:
            raise ValueError("Creation journal belongs to another lifecycle")
        complete = self.snapshot.get("completed") is True
        cancelled = bool(self.snapshot.get("cancellation")) and (kind == RESIDENT_TASK or bool(row["payload"]["scope_id"]))
        terminal = complete or cancelled
        settle = terminal and row["state"] in ("queued", "running", "expiring")
        store.record(connection, kind, self.key, values={"subject": rid},
                     merge={"payload": {"allocation": allocation},
                            "progress": {} if journal or terminal else {"society_checkpoint": checkpoint},
                            "result_ref": {"society_checkpoint": checkpoint} if terminal else {}},
                     remove={"progress": [("society_checkpoint",)]},
                     terminal=("succeeded" if complete else "cancelled") if settle else None)

    def _lock_workspace_dependencies(self, connection):
        if self.key.partition(':')[0] in WORKSPACE_INTENT_KINDS:
            get_directory_cleanup_store().lock(connection)

    def complete(self, connection):
        self.snapshot['completed'] = True
        self._save_open(connection)


@contextmanager
def resident_creation_intent(resource_id, *, operation_id=None):
    """Lock the frozen allocation with the same key used by creation/recovery."""
    from management_common.portal.database import portal_database
    db = portal_database(schema='directory_lifecycle')
    if operation_id is None:
        with db.read() as conn:
            rows = conn.execute(intent_rows()+" AND t.kind IN (%s,%s) AND t.subject=%s",
                                (FORK_TASK,RESIDENT_TASK,resource_id)).fetchall()
        if len(rows) != 1:
            raise ValueError('Creation requires one unambiguous frozen Resident intent')
        key = rows[0]['operation_id']
    else:
        key = operation_id
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
    with db.advisory_lock(lock):
        with db.read() as conn:
            row = read_intent(conn, key)
        if row is None or (row['snapshot'].get('record') or {}).get('resident_id') != resource_id:
            from .resident.lifecycle import LifecyclePermanentFailure
            raise LifecyclePermanentFailure(f'Registration allocation {key} for {resource_id} requires manual review')
        intent = CreationIntent.__new__(CreationIntent)
        intent.db, intent.key = db, key
        intent.request, intent.snapshot = row['request'], row['snapshot']
        yield intent


def record_intent_cancellation(intent, actor, connection, *, reason=None):
    from management_common.clock import utc_now_iso
    disposition = {'actor': actor} if actor else {'source': 'creation_lifecycle', 'reason': reason}
    intent.snapshot['cancellation'] = {**disposition, 'at': utc_now_iso()}
    intent.save(connection)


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
    from management_common.tasks import store
    from management_common.portal.database import _database_schema
    from management_portal.resources.creation import creation_operation_key

    db = portal_database(schema='directory_lifecycle')
    fork = key.partition(':')[0] in FORK_KINDS
    lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
    job = store.current_attempt()
    if job and (job["task_id"] != key or job["kind"] != (FORK_TASK if fork else LINEAGE_TASK)):
        raise ValueError("Creation deadline task does not own this operation")

    with db.advisory_lock(lock, blocking=False) as acquired, db.transaction() as conn:
        def waiting(reason):
            if job:
                store.finish(conn, job, delay=300, error=reason)
                return None
            return 300

        def fail(reason):
            if not job:
                raise ValueError(reason)
            if store.finish(conn, job, state="failed", error=reason):
                _mark_review(conn, key, reason)

        if not acquired:
            return waiting("Creation writer holds the allocation lock")
        row = read_intent(conn,key)
        if not row:
            return fail("Creation task has no frozen allocation")
        snapshot = row["snapshot"]
        if snapshot.get("completed"):
            return
        if snapshot.get("expiry_review"):
            return fail(snapshot["expiry_review"])
        rid = snapshot.get("resident_id") or snapshot.get("lineage_id")
        journal = conn.execute("SELECT actor,operation_id,aborted,cleanup_complete,completed FROM resource_creations "
                               "WHERE resource_id=%s", (rid,)).fetchone()
        if snapshot.get("cancellation") and (not journal or journal["cleanup_complete"]):
            return
        if not fork:
            return waiting("Lineage creation awaits owner registration")
        resident = conn.execute(f'SELECT 1 FROM "{_database_schema("society")}".residents WHERE resident_id=%s',
                                (rid,)).fetchone()
        if not journal:
            if resident:
                return fail("Registered Resident has no matching Fork journal; manual review required")
            return waiting("Fork allocation awaits directory preparation")
        if journal["operation_id"] != creation_operation_key(journal["actor"], key):
            return fail("Fork journal belongs to another allocation; manual review required")
        if journal["aborted"] and journal["cleanup_complete"] and not resident:
            return fail("Fork directory creation was aborted and cleanup completed")
        if journal["completed"] or resident:
            return fail("Fork registration and its allocation outcome disagree; manual review required")
        return waiting("Fork directory cleanup is pending" if journal["aborted"] else "Fork registration is pending")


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
            row = read_intent(conn,key)
        if row and not (row['snapshot'].get('completed') or row['snapshot'].get('expiry_review')):
            intent = CreationIntent.__new__(CreationIntent)
            intent.db, intent.key = db, key
            intent.request, intent.snapshot = row['request'], row['snapshot']
            # The lifecycle owns scoped cleanup. Without its exact directory
            # journal an allocation alone cannot authorize destructive action.
            with db.transaction() as conn:
                journal = conn.execute("SELECT operation_id FROM resource_creations WHERE resource_id=%s",
                                       (subject(intent.snapshot),)).fetchone()
                if row["scope_id"] or not journal or journal["operation_id"] != row["journal_id"]:
                    _mark_review(conn, key, "Allocation expired without confirmed registration; owner review required")
                    return
            try:
                _cancel_unregistered_identity(intent, reason)
            except (ValueError, FileExistsError) as exc:
                # Preserve the existing claims and expose an operator-owned
                # terminal outcome when durable ownership cannot be established.
                with db.transaction() as conn:
                    _mark_review(conn, key, type(exc).__name__)


def _mark_review(conn,key,reason):
    row = read_intent(conn,key)
    if row:
        intent = CreationIntent.__new__(CreationIntent)
        intent.key = key
        intent.snapshot = {**row["snapshot"],"expiry_review":reason}
        intent._save_open(conn)


def register_handlers():
    from management_portal.resources.business_tasks import register
    register(FORK_TASK, check_creation_deadline, expire_creation_deadline)
    register(LINEAGE_TASK, check_creation_deadline, expire_creation_deadline)
