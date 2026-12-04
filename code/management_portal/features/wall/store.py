"""WALL projects, work items and reading state have separate domain tables."""
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from contextlib import contextmanager
from functools import lru_cache
from . import job_tasks
from psycopg.types.json import Jsonb
from management_common.domain_database import DomainDatabase
from management_common.relational_rows import identifier, read_rows, sync_rows
from management_common.database.time import encode_times, decode_times
from management_common.location_records import located_record, stored_record

TIME_FIELDS = {'wall_jobs': ('created_at', 'completed_at', 'updated_at'),
               'wall_resident_cleanup': ('retry_at',)}

JOB_TEXT = ('action','backend_route_id','block','effect_id','event_id','event_source_id','trigger_path_id','lineage_id','message','message_id','project','publication_commit','resident_id','resident_scope','retry_of','retry_requested_by','routing_note','source_id','summary','title','lineage_scope','backend','schema')
SUBMISSION_TEXT = ('request_id', 'idempotency_key', 'instruction_id', 'instruction')
JOB_TEXT += SUBMISSION_TEXT
JOB_JSON = ('recommendation','tau_failure','operation_error')
JOB_ARRAY = ('published_blocks','published_paths','result_block_ids','test_case_ids','test_run_ids')
TABLES = {
 'wall_projects': {'id':'TEXT PRIMARY KEY','title':'TEXT','root':'TEXT','project_id':'TEXT','automation':'JSONB','schedules':'JSONB','deleting':'BOOLEAN'},
 'wall_jobs': {'id':'TEXT PRIMARY KEY',**{k:'TEXT' for k in JOB_TEXT},**{k:'JSONB' for k in JOB_JSON},**{k:'TEXT[]' for k in JOB_ARRAY},'tau_run_id':'TEXT','created':'BOOLEAN'},
 'wall_discussions': {'binding_key':'TEXT PRIMARY KEY','backend':'TEXT','created':'BOOLEAN','lineage_id':'TEXT','lineage_scope':'TEXT','resident_id':'TEXT','resident_scope':'TEXT','schema':'TEXT','project':'TEXT','block':'TEXT'},
 'wall_resident_cleanup': {'cleanup_key':'TEXT PRIMARY KEY','project':'TEXT','block':'TEXT','actor':'TEXT','resident_ids':'TEXT[]','removed':'BOOLEAN','attempt':'BIGINT','retry_at':'TIMESTAMPTZ','error':'TEXT'},
}
DDL = '\n'.join('CREATE TABLE IF NOT EXISTS '+table+' ('+','.join(identifier(k)+' '+v for k,v in fields.items())+');' for table,fields in TABLES.items()) + """
CREATE INDEX IF NOT EXISTS wall_projects_parent_idx ON wall_projects(project_id);
CREATE TABLE IF NOT EXISTS wall_readers (actor TEXT NOT NULL,project TEXT NOT NULL,PRIMARY KEY(actor,project));
CREATE TABLE IF NOT EXISTS wall_reads (actor TEXT NOT NULL,project TEXT NOT NULL,block TEXT NOT NULL,revision TEXT NOT NULL,PRIMARY KEY(actor,project,block));
CREATE TABLE IF NOT EXISTS wall_reviews (actor TEXT NOT NULL,project TEXT NOT NULL,block TEXT NOT NULL,revision TEXT NOT NULL,PRIMARY KEY(actor,project,block));
CREATE TABLE IF NOT EXISTS wall_unregister_audit (
    audit_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    wall_id TEXT NOT NULL, project_id TEXT NOT NULL, actor TEXT NOT NULL,
    authority TEXT NOT NULL, removed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS wall_fixture_registrations (
    scope_id TEXT NOT NULL, wall_id TEXT NOT NULL, project_id TEXT NOT NULL,
    unregister_audit_id BIGINT REFERENCES wall_unregister_audit(audit_id),
    PRIMARY KEY (scope_id, wall_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS wall_fixture_live_registration ON wall_fixture_registrations(wall_id)
    WHERE unregister_audit_id IS NULL;
CREATE TABLE IF NOT EXISTS wall_settings (name TEXT PRIMARY KEY, enabled BOOLEAN NOT NULL);
"""
# Older instances already have wall_jobs. Add the nullable receipt fields without
# rewriting historical jobs, and avoid taking an ALTER lock on every process start.
DDL += '\n'.join("""
DO $upgrade$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute
                   WHERE attrelid = 'wall_jobs'::regclass AND attname = '%s' AND NOT attisdropped) THEN
        ALTER TABLE wall_jobs ADD COLUMN %s %s;
    END IF;
END
$upgrade$;
""" % (name, identifier(name), kind)
    for name, kind in TABLES['wall_jobs'].items() if name in SUBMISSION_TEXT)


@lru_cache(maxsize=8)
def _database(dsn,namespace):
    return DomainDatabase('portal_wall','wall',DDL)


def database():
    return _database(portal_database_url(),configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def require_no_registrations(project_id):
    """A successor with the same name must never inherit old WALL registrations."""
    with database().read() as connection:
        rows = connection.execute(
            "SELECT id FROM wall_projects WHERE project_id=%s AND id<>'portal' ORDER BY id", (project_id,),
        ).fetchall()
    if rows:
        keys = ", ".join(row["id"] for row in rows)
        raise ValueError(f"请先注销该 Project 的 WALL 工程：{keys}")


@contextmanager
def guard_project_deletion(project_id):
    """Fence new registrations until the authorized parent deletion commits."""
    from management_common.site.config import portal_project_ids
    from management_portal.resources.project_deletion_effects import exclusive

    with exclusive(project_id):
        with database().read() as connection:
            portal = connection.execute(
                "SELECT project_id FROM wall_projects WHERE id='portal'",
            ).fetchone()
        portal_parent = portal["project_id"] if portal else next(iter(portal_project_ids()), "")
        if project_id == portal_parent:
            raise ValueError("该 Project 是内置 WALL 工程的归属，不能删除")
        require_no_registrations(project_id)
        yield


def write(c,value,previous_jobs=None):
    if previous_jobs is None:
        previous_jobs = _jobs(c)
    for name in ('projects','jobs','discussions','resident_cleanup'):
        table='wall_'+name
        fields=TABLES[table]
        key=next(iter(fields))
        rows=[]
        for identity,item in value.get(name,{}).items():
            if key in item and item[key]!=identity:
                raise ValueError('WALL identity mismatch')
            if name == 'jobs':
                job = {**item, 'id': identity}
                previous = previous_jobs.get(identity)
                if job != previous:
                    job_tasks.save(c, job, previous)
                item = {k: v for k, v in item.items() if k not in job_tasks.FIELDS}
            rows.append(encode_times(stored_record({key:identity,**item}), TIME_FIELDS.get(table, ())))
        sync_rows(c,table,(key,),tuple(k for k in fields if k!=key),rows,json_columns=tuple(k for k,v in fields.items() if v=='JSONB'))
    sync_rows(c,'wall_readers',('actor','project'),(),[{'actor':a,'project':p} for a,projects in value.get('reads',{}).items() for p in projects])
    for name in ('reads','reviews'):
        sync_rows(c,'wall_'+name,('actor','project','block'),('revision',),[{'actor':a,'project':p,'block':b,'revision':v} for a,projects in value.get(name,{}).items() for p,blocks in projects.items() for b,v in blocks.items()])


def _jobs(connection, job_id=None, *, lock=False):
    predicate = " AND w.id=%s" if job_id is not None else ""
    rows = connection.execute(f"""
        SELECT w.*, t.actor,t.state,t.progress,t.created_at,t.updated_at,t.ended_at,t.last_error,t.cancel_requested_at
        FROM wall_jobs w JOIN {job_tasks.table()} t ON t.kind=%s AND w.id=t.task_id
        {predicate} {"FOR UPDATE OF t" if lock else ""}
        """, (job_tasks.KIND, job_id) if job_id is not None else (job_tasks.KIND,))
    jobs = {}
    for record in rows:
        task = dict(record)
        business = {k: task[k] for k in TABLES["wall_jobs"]}
        job = decode_times(job_tasks.project(business, task), TIME_FIELDS["wall_jobs"], format="seconds")
        jobs[job["id"]] = {k: v for k, v in job.items() if v is not None}
    return jobs


class WallState:
    def transaction(self):
        return database().transaction('wall')

    def set_scheduling_enabled(self, enabled: bool) -> None:
        with self.transaction() as connection:
            connection.execute('''INSERT INTO wall_settings(name,enabled) VALUES ('scheduled_jobs',%s)
                ON CONFLICT (name) DO UPDATE SET enabled=EXCLUDED.enabled''', (enabled,))

    @staticmethod
    def _scheduling_enabled(connection):
        setting = connection.execute("SELECT enabled FROM wall_settings WHERE name='scheduled_jobs'").fetchone()
        return bool(setting['enabled']) if setting else True

    def read_scheduling_enabled(self):
        with database().read() as c:
            return self._scheduling_enabled(c)

    def read_maintenance(self, *, now):
        """Only actionable maintenance work, never completed jobs or reader history."""
        with database().read() as c:
            enabled = self._scheduling_enabled(c)
            projects = {row['id']: located_record({k: v for k, v in row.items() if v is not None})
                        for row in read_rows(c, 'wall_projects')} if enabled else {}
            cleanup = {(row['project'], row['actor']) for row in c.execute(
                '''SELECT DISTINCT project,actor FROM wall_resident_cleanup
                   WHERE retry_at IS NULL OR retry_at<=to_timestamp(%s)''', (now,))}
            return {'scheduling_enabled': enabled, 'projects': projects,
                    'cleanup': cleanup}

    def claim_schedule(self, project, name, *, now):
        """Claim a due plan under the same domain lock as other WALL mutations."""
        with self.transaction() as c:
            if not self._scheduling_enabled(c):
                return False
            row = c.execute('SELECT automation,schedules,deleting FROM wall_projects WHERE id=%s', (project,)).fetchone()
            if row is None or row['deleting']:
                return False
            column = 'automation' if name == 'analyse' else 'schedules'
            plans = dict(row[column] or {})
            config = plans if name == 'analyse' else plans.get(name, {})
            if not config.get('enabled') or now - config.get('last_run', 0) < config.get('interval_minutes', 60) * 60:
                return False
            config['last_run'] = now
            c.execute('UPDATE wall_projects SET ' + identifier(column) + '=%s WHERE id=%s', (Jsonb(plans), project))
            return True

    def read_job(self, job_id):
        with database().read() as connection:
            job = _jobs(connection, job_id).get(job_id)
            return located_record(job) if job else None

    def patch_job(self, job_id, changes, now):
        with self.transaction() as c:
            job_tasks.lock_attempt(c, job_id)
            current = _jobs(c, job_id, lock=True)[job_id]
            if current["status"] not in job_tasks.ACTIVE:
                return located_record(current)
            job = {**current, **changes, "updated_at": now}
            job_tasks.save(c, job, current)
            if changes.get("cancel_requested"):
                job_tasks.enqueue_stop(c, job)
            business = stored_record({k: v for k, v in changes.items() if k not in job_tasks.FIELDS})
            if business:
                fields = TABLES["wall_jobs"]
                values = [Jsonb(v) if fields[k] == "JSONB" else v for k, v in business.items()]
                assignments = ",".join(identifier(k) + "=%s" for k in business)
                c.execute(f"UPDATE wall_jobs SET {assignments} WHERE id=%s", (*values, job_id))
            return located_record(job)

    def record_stop_receipt(self, stop_id, job_id, handle):
        """Keep the recovered input locator even if its original job is already cancelled."""
        from management_portal.society_service.workflow.lineage_workflows import HANDLE_FIELDS

        with self.transaction() as c:
            job_tasks.lock_attempt(c, stop_id)
            fields = {k: handle[k] for k in (*HANDLE_FIELDS, "message_id") if handle.get(k)}
            values = tuple(fields.values())
            assignments = ",".join(identifier(k) + "=%s" for k in fields)
            changed = c.execute(f"UPDATE wall_jobs SET {assignments} WHERE id=%s AND request_id=%s "
                                "AND (message_id IS NULL OR message_id='' OR message_id=%s)",
                                (*values, job_id, handle["request_id"], handle["message_id"])).rowcount
            if changed:
                receipt = {"submission_state": "submitted", "submission_reason": ""}
                c.execute(f"UPDATE {job_tasks.table()} SET progress=progress || %s, updated_at=clock_timestamp() "
                          "WHERE kind=%s AND task_id=%s", (Jsonb(receipt), job_tasks.KIND, job_id))

    def read_projects(self):
        with database().read() as c:
            return {row['id']: located_record({key: value for key, value in row.items() if value is not None})
                    for row in read_rows(c, 'wall_projects')}

    def read(self,default=None):
        with database().read() as c:
            value={'scheduling_enabled': self._scheduling_enabled(c)}
            value['jobs'] = _jobs(c)
            for name in ('projects','discussions','resident_cleanup'):
                table='wall_'+name
                key=next(iter(TABLES[table]))
                value[name]={r[key]:{k:v for k,v in decode_times(r, TIME_FIELDS.get(table, ()), format='seconds').items()
                                    if v is not None and (key=='id' or k!=key)} for r in read_rows(c,table)}
            value.update(reads={},reviews={})
            for r in read_rows(c,'wall_readers'):
                value['reads'].setdefault(r['actor'],{})[r['project']]={}
            for name in ('reads','reviews'):
                for r in read_rows(c,'wall_'+name):
                    value[name].setdefault(r['actor'],{}).setdefault(r['project'],{})[r['block']]=r['revision']
            return located_record(value)

    def replace(self,value,previous_jobs=None):
        with self.transaction() as c:
            write(c,value,previous_jobs)


def initialize_distributed_scheduling(connection, enabled: bool) -> bool:
    """Initialize the destination settings in the exporter's transaction."""
    connection.execute(DDL)
    old = connection.execute("SELECT enabled FROM wall_settings WHERE name='scheduled_jobs'").fetchone()
    if old:
        return True
    connection.execute("INSERT INTO wall_settings(name,enabled) VALUES('scheduled_jobs',%s)", (enabled,))
    return False
