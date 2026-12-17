"""Native script inputs and results, projected with their permanent task rows."""
from management_common.tasks import store as task_store

from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from psycopg.types.json import Jsonb
from management_common.database.time import encode_times, decode_times
from management_common.location_records import located_record, stored_record

from . import tasks

RECORD_RETENTION_DAYS = tasks.RECORD_DAYS
ARTIFACT_RETENTION_DAYS = tasks.ARTIFACT_DAYS
RETENTION_BATCH = 100

TEXT_FIELDS = ('lineage_id','trigger_path_id','effect_id','caller_id','admission','cwd','path','runtime',
               'sha256','unit','exclusive_key','stderr_tail','error_code','trigger_type')
JSON_FIELDS = ('arguments','outputs','artifacts','identity')
COLUMNS = {**{k:'TEXT' for k in TEXT_FIELDS}, **{k:'JSONB' for k in JSON_FIELDS},
           'argv':'TEXT[]','exit_code':'BIGINT','timeout_seconds':'BIGINT',
           'stdout_truncated':'BOOLEAN','stderr_truncated':'BOOLEAN','duration_seconds':'DOUBLE PRECISION'}
DDL = 'CREATE TABLE IF NOT EXISTS runs (script_run_id TEXT PRIMARY KEY,' + ','.join('"'+k+'" '+v for k,v in COLUMNS.items()) + ');' + """
CREATE INDEX IF NOT EXISTS script_lineage_lookup ON runs(lineage_id);
CREATE UNIQUE INDEX IF NOT EXISTS script_admission_idx ON runs(admission) WHERE admission<>'';
CREATE INDEX IF NOT EXISTS script_exclusive_lookup ON runs(lineage_id,exclusive_key);
CREATE INDEX IF NOT EXISTS script_effect_runs ON runs(lineage_id,effect_id,path);
"""


def first_distinct_failure(record):
    """Read the committed outcome and its neighbors from one statement snapshot."""
    with domain().read() as conn:
        row = conn.execute(f"""
            WITH current AS (
                SELECT * FROM {tasks.runs()} run WHERE script_run_id=%s
            ), neighbors AS (
                SELECT r.script_run_id, r.finished_at,
                       (r.status,r.error_code,r.exit_code,r.stderr_tail,r.sha256)
                       IS DISTINCT FROM (c.status,c.error_code,c.exit_code,c.stderr_tail,c.sha256) AS differs,
                       (r.finished_at,r.script_run_id) < (c.finished_at,c.script_run_id) AS older
                FROM {tasks.runs()} r JOIN current c ON
                    (r.lineage_id,r.effect_id,r.path)=(c.lineage_id,c.effect_id,c.path)
                    AND r.argv IS NOT DISTINCT FROM c.argv
                    AND r.arguments IS NOT DISTINCT FROM c.arguments
                WHERE r.script_run_id<>c.script_run_id AND r.finished_at IS NOT NULL
                    AND r.finished_at >= c.finished_at - (%s * interval '1 day')
                    AND (r.status='succeeded' OR (r.status IN ('failed','timed_out','lost')
                         AND r.error_code IS DISTINCT FROM 'script.orphan_recovered'))
            )
            SELECT NOT EXISTS (SELECT FROM neighbors WHERE NOT older AND differs)
                AND coalesce((SELECT differs FROM neighbors WHERE older
                              ORDER BY finished_at DESC,script_run_id DESC LIMIT 1),true)
            FROM current WHERE finished_at IS NOT NULL""",
            (record["script_run_id"], RECORD_RETENTION_DAYS)).fetchone()
    return bool(row and row[0])


@lru_cache(maxsize=8)
def _domain(dsn, namespace):
    return DomainDatabase('script_runs','execution',DDL)


def domain():
    return _domain(portal_database_url(),configuration().database_namespace)


def _record(row):
    if row is None:
        return None
    return located_record({k: v for k, v in decode_times(row, ('started_at', 'finished_at')).items()
            if v is not None or k == 'exit_code'})


def _values(row):
    unknown = set(row) - {'script_run_id','status','started_at','finished_at','notified','cancel_requested', *COLUMNS}
    if unknown:
        raise ValueError(f'Unknown script run fields: {sorted(unknown)}')
    encoded = encode_times(stored_record(row), ('started_at', 'finished_at'))
    return tuple(Jsonb(encoded.get(k)) if k in JSON_FIELDS else encoded.get(k) for k in COLUMNS)


def admit(record):
    """Serialize only competing admissions; no historical records are loaded."""
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from . import runtime
    queue = get_directory_cleanup_store()
    admission, exclusive = record.get('admission'), record.get('exclusive_key')
    keys = []
    if admission:
        keys.append('admission:' + admission)
    if exclusive:
        keys.append('exclusive:' + record['lineage_id'] + ':' + exclusive)
    with domain().transaction() as c:
        queue.assert_available(runtime.RUN_ROOT / record['script_run_id'], connection=c)
        for key in sorted(keys):
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':' || %s, 0))", (key,))
        if admission:
            existing = c.execute(f'SELECT * FROM {tasks.runs()} run WHERE admission=%s', (admission,)).fetchone()
            if existing:
                return _record(existing), 'replayed'
        if exclusive:
            existing = c.execute(f"SELECT * FROM {tasks.runs()} run WHERE lineage_id=%s AND exclusive_key=%s AND status='running' LIMIT 1",
                                 (record['lineage_id'], exclusive)).fetchone()
            if existing:
                return _record(existing), 'already_running'
        columns = ','.join('"' + k + '"' for k in COLUMNS)
        c.execute(f'INSERT INTO runs (script_run_id,{columns}) VALUES ({",".join(["%s"] * (len(COLUMNS)+1))})',
                  (record['script_run_id'], *_values(record)))
        tasks.accept(c, record)
        if record["status"] in tasks.TERMINAL:
            tasks.record_outcome(c, record)
        row = _read(c, record["script_run_id"])
        return _record(row), 'created'


def _read(c, identifier, *, lock=False):
    if lock:
        c.execute('SELECT script_run_id FROM runs WHERE script_run_id=%s FOR UPDATE', (identifier,)).fetchone()
        tasks.require_current_attempt(c, identifier)
    return c.execute(f'SELECT * FROM {tasks.runs()} run WHERE script_run_id=%s', (identifier,)).fetchone()


def get(identifier):
    with domain().read() as c:
        return _record(_read(c, identifier))


@contextmanager
def edit(identifier):
    """Only the selected run is locked; external launch/stop stays outside."""
    with domain().transaction() as c:
        row = _record(_read(c, identifier, lock=True))
        before = deepcopy(row)
        yield row
        if row is not None and row != before:
            if row.get("cancel_requested") and not before.get("cancel_requested"):
                task_store.record(c, tasks.RUN, identifier, match=task_store.Match(states=task_store.OPEN_STATES), cancelled_at=task_store.NOW)
            if row["status"] != before["status"] and row["status"] in tasks.TERMINAL:
                if row.get("identity"):
                    row["identity"].pop("native_process", None)
                tasks.record_outcome(c, row)
            assignments = ','.join('"' + k + '"=%s' for k in COLUMNS)
            c.execute(f'UPDATE runs SET {assignments} WHERE script_run_id=%s', (*_values(row), identifier))


def list_runs(arguments):
    fields = [k for k in ('lineage_id', 'effect_id', 'status', 'path') if arguments.get(k)]
    predicate = ' AND '.join(k + '=%s' for k in fields) or 'TRUE'
    values = tuple(arguments[k] for k in fields)
    limit = min(200, max(1, int(arguments.get('limit', 50))))
    with domain().read() as c:
        total = c.execute(f'SELECT count(*) AS total FROM {tasks.runs()} run WHERE {predicate}', values).fetchone()['total']
        rows = c.execute(f'SELECT * FROM {tasks.runs()} run WHERE {predicate} ORDER BY started_at DESC,script_run_id DESC LIMIT %s', (*values, limit)).fetchall()
    return {'runs': [_record(row) for row in rows], 'total': total}


def expire_artifacts(identifier):
    """Reserve file cleanup once in the same transaction as the retention checkpoint."""
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.directory.retention import enqueue_directory_cleanup
    from . import runtime
    with domain().transaction() as c:
        queue = get_directory_cleanup_store()
        queue.lock(c)
        row = _record(_read(c, identifier, lock=True))
        if row is None or not row.get("finished_at"):
            return False
        eligible = c.execute(f"""SELECT 1 FROM {tasks.table()} WHERE kind=%s AND task_id=%s
               AND ended_at <= now() - %s * interval '1 day'""",
               (tasks.RUN, identifier, ARTIFACT_RETENTION_DAYS)).fetchone()
        if eligible:
            enqueue_directory_cleanup(runtime.RUN_ROOT / identifier, owner_id=identifier,
                        operation_id='expire:' + identifier, actor='directory-retention', connection=c)
        return bool(eligible)


def delete_expired(identifier):
    """Keep the permanent task history when its delivered business result expires."""
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.directory.retention import enqueue_directory_cleanup
    from . import runtime
    with domain().transaction() as c:
        get_directory_cleanup_store().lock(c)
        row = _record(_read(c, identifier, lock=True))
        if row is None:
            return True
        if not row.get("notified") or not row.get("finished_at"):
            return False
        deleted = c.execute(f"""DELETE FROM runs r USING {tasks.table()} t
              WHERE r.script_run_id=%s AND t.task_id=r.script_run_id AND t.kind=%s
              AND t.ended_at < now() - %s * interval '1 day'""",
              (identifier, tasks.RUN, RECORD_RETENTION_DAYS)).rowcount
        if deleted:
            enqueue_directory_cleanup(runtime.RUN_ROOT / identifier, owner_id=identifier,
                        operation_id='expire:' + identifier, actor='directory-retention', connection=c)
        return bool(deleted)


def pending(after="", limit=100):
    """Page active native units for directory and Lineage mutation guards."""
    with domain().read() as c:
        return [_record(row) for row in c.execute(
            f"""SELECT run.* FROM {tasks.runs()} run
                JOIN {tasks.table()} t ON t.kind=%s AND t.task_id=run.script_run_id
                WHERE t.ended_at IS NULL AND t.task_id>%s
                ORDER BY t.task_id LIMIT %s""", (tasks.RUN, after, limit))]

def record_process(identifier, **fields):
    """Serialize the detached runner and launch acknowledgement on the admission."""
    with edit(identifier) as row:
        if not row or row["status"] != "running":
            return False
        process = row.setdefault("identity", {}).setdefault("native_process", {})
        process.update(fields)
        return True


def finish(identifier, result):
    if result["status"] not in tasks.TERMINAL:
        raise ValueError("Expected a terminal ScriptRun result")
    with edit(identifier) as row:
        if row and row["status"] == "running":
            row.update(result)
