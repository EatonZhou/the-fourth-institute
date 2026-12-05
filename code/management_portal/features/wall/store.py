"""WALL projects, work items and reading state have separate domain tables."""
from management_common.tasks import store as task_store

from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from contextlib import contextmanager
from functools import lru_cache
from . import cleanup_tasks, job_tasks
import psycopg
from psycopg.types.json import Jsonb
from management_common.domain_database import DomainDatabase
from management_common.relational_rows import identifier, read_rows, sync_rows
from management_common.database.time import encode_times, decode_times
from management_common.location_records import located_record, stored_record

TIME_FIELDS = {'wall_jobs': ('created_at', 'completed_at', 'updated_at')}

JOB_TEXT = ('action','backend_route_id','block','effect_id','event_id','event_source_id','trigger_path_id','lineage_id','message','message_id','project','publication_commit','resident_id','resident_scope','retry_of','retry_requested_by','routing_note','source_id','summary','title','lineage_scope','backend','schema')
SUBMISSION_TEXT = ('request_id', 'idempotency_key', 'instruction_id', 'instruction')
JOB_TEXT += SUBMISSION_TEXT
JOB_JSON = ('recommendation','tau_failure','operation_error')
JOB_ARRAY = ('published_blocks','published_paths','result_block_ids','test_case_ids','test_run_ids')
TABLES = {
 'wall_projects': {'id':'TEXT PRIMARY KEY','title':'TEXT','root':'TEXT','project_id':'TEXT','automation':'JSONB','schedules':'JSONB','deleting':'BOOLEAN'},
 'wall_jobs': {'id':'TEXT PRIMARY KEY',**{k:'TEXT' for k in JOB_TEXT},**{k:'JSONB' for k in JOB_JSON},**{k:'TEXT[]' for k in JOB_ARRAY},'tau_run_id':'TEXT','created':'BOOLEAN'},
 'wall_discussions': {'binding_key':'TEXT PRIMARY KEY','backend':'TEXT','created':'BOOLEAN','lineage_id':'TEXT','lineage_scope':'TEXT','resident_id':'TEXT','resident_scope':'TEXT','schema':'TEXT','project':'TEXT','block':'TEXT'},
}
DDL = '\n'.join('CREATE TABLE IF NOT EXISTS '+table+' ('+','.join(identifier(k)+' '+v for k,v in fields.items())+');' for table,fields in TABLES.items()) + """
CREATE INDEX IF NOT EXISTS wall_projects_parent_idx ON wall_projects(project_id);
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


@contextmanager
def project_lock(project_id):
    """Serialize project workflows while their cleanup checkpoints commit independently."""
    owner = database().database
    with psycopg.connect(owner.dsn, application_name="wall-project-lock") as fence:
        fence.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                      (owner.schema + ":wall-project:" + project_id,))
        yield


def install():
    """Install current owner tables explicitly before serving requests."""
    from management_common.state.registry import install_notifications
    from .declaration import STATE

    database().install()
    with database().transaction() as connection:
        install_notifications(connection, (STATE,))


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
    for name in ('projects','jobs','discussions'):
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

    def read_maintenance(self, *, now):
        """Only actionable maintenance work, never completed jobs or reader history."""
        with database().read() as c:
            projects = {row['id']: located_record({k: v for k, v in row.items() if v is not None})
                        for row in read_rows(c, 'wall_projects')}
            return {'projects': projects}

    def claim_schedule(self, project, name, *, now):
        """Claim a due plan under the same domain lock as other WALL mutations."""
        with self.transaction() as c:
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
                task_store.record(c, job_tasks.KIND, job_id, merge={"progress": receipt})

    def read_projects(self):
        with database().read() as c:
            return {row['id']: located_record({key: value for key, value in row.items() if value is not None})
                    for row in read_rows(c, 'wall_projects')}

    def read(self,default=None):
        with database().read() as c:
            value={}
            value['jobs'] = _jobs(c)
            for name in ('projects','discussions'):
                table='wall_'+name
                key=next(iter(TABLES[table]))
                value[name]={r[key]:{k:v for k,v in decode_times(r, TIME_FIELDS.get(table, ()), format='seconds').items()
                                    if v is not None and (key=='id' or k!=key)} for r in read_rows(c,table)}
            value["resident_cleanup"] = cleanup_tasks.active(c)
            return located_record(value)

    def replace(self,value,previous_jobs=None):
        with self.transaction() as c:
            write(c,value,previous_jobs)
