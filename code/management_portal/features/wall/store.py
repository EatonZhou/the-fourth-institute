"""WALL projects, work items and reading state have separate domain tables."""
from management_common.tasks import store as task_store

from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from contextlib import contextmanager
from functools import lru_cache
from . import cleanup_tasks, job_tasks
import hashlib
import os
from pathlib import Path
from psycopg.types.json import Jsonb
from management_common.domain_database import DomainDatabase
from management_common.relational_rows import identifier, read_rows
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
@lru_cache(maxsize=8)
def _database(dsn,namespace):
    return DomainDatabase('portal_wall','wall',DDL)


def database():
    return _database(portal_database_url(),configuration().database_namespace)


class ProjectBusy(ValueError):
    """Another request owns the project workflow."""


@contextmanager
def project_lock(project_id):
    owner = database().database
    key = hashlib.sha256(f"{owner.schema}:wall-project:{project_id}".encode()).digest()[:8]
    with owner.advisory_lock(int.from_bytes(key, "big", signed=True), blocking=False) as acquired:
        if not acquired:
            raise ProjectBusy("WALL 工程正在处理其他操作，请稍后重试")
        yield


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def rename_project(connection, old_id, new_id, *, apply):
    """Change the access binding under the same lock as DomainDatabase.transaction('wall')."""
    namespace = database().database.schema
    table = f'{identifier(namespace)}.wall_projects'
    if not connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]:
        return {}
    if apply:
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           (namespace + ":wall:wall",))
        count = connection.execute(f"UPDATE {table} SET project_id=%s WHERE project_id=%s",
                                   (new_id, old_id)).rowcount
    else:
        count = connection.execute(f"SELECT count(*) FROM {table} WHERE project_id=%s", (old_id,)).fetchone()[0]
    return {"portal_wall.wall_projects": count} if count else {}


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


def portal_root() -> Path:
    """Both listeners edit the instance's shared source checkout."""
    return Path(os.environ.get("WALL_PORTAL_ROOT") or configuration().manifest.code_root())


def _projects(rows):
    projects = {}
    for row in rows:
        record = {k: v for k, v in dict(row).items() if v is not None}
        if record["id"] == "portal":
            # Only its preferences and Project binding belong to the database.
            record["root"] = str(portal_root())
        # The old registration seed had no actor or run metadata. It was
        # never a user's authorization. Leave every saved plan untouched.
        if record.get("automation") == {"enabled": False, "interval_minutes": 60, "auto_fix": True}:
            from .schedules import initial_automation
            record["automation"] = initial_automation()
        projects[record["id"]] = record
    return projects


def _save(connection, name, identity, item, previous=None):
    """Save one locked business record and its task in the same transaction."""
    table = 'wall_' + name
    fields = TABLES[table]
    key = next(iter(fields))
    if key in item and item[key] != identity:
        raise ValueError("WALL identity mismatch")
    if name == "jobs":
        job_tasks.save(connection, {**item, "id": identity}, previous)
        item = {k: v for k, v in item.items() if k not in job_tasks.FIELDS}
    if name == "projects" and identity == "portal":
        item = {k: v for k, v in item.items() if k != "root"}
    row = encode_times(stored_record({key: identity, **item}), TIME_FIELDS.get(table, ()))
    if extra := set(row) - set(fields):
        raise ValueError(f"Unknown {table} fields: {sorted(extra)}")
    names = [identifier(k) for k in fields]
    assignments = ",".join(f"{k}=excluded.{k}" for k in names[1:])
    values = [Jsonb(row.get(k)) if kind == "JSONB" else row.get(k) for k, kind in fields.items()]
    connection.execute(f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join(['%s'] * len(fields))}) "
                       f"ON CONFLICT ({key}) DO UPDATE SET {assignments}", values)


def _jobs(connection, job_id=None, *, project=None, actor=None, block=None, action=None, active=False, lock=False):
    conditions = []
    params = [job_tasks.KIND]
    for field, value in (("w.id", job_id), ("w.project", project), ("t.actor", actor),
                         ("w.block", block), ("w.action", action)):
        if value is not None:
            conditions.append(f" AND {field}=%s")
            params.append(value)
    if active:
        conditions.append(" AND t.state=ANY(%s)")
        params.append(list(task_store.OPEN_STATES))
    predicate = "".join(conditions)
    rows = connection.execute(f"""
        SELECT w.*, t.actor,t.state,t.progress,t.created_at,t.updated_at,t.ended_at,t.last_error,t.cancel_requested_at
        FROM wall_jobs w JOIN {job_tasks.table()} t ON t.kind=%s AND w.id=t.task_id
        {predicate} {"FOR UPDATE OF t" if lock else ""}
        """, params)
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

    def snapshot(self):
        return database().database.snapshot()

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

    def read_projects(self, key=None):
        with database().read() as c:
            rows = (c.execute("SELECT * FROM wall_projects WHERE id=%s", (key,)) if key is not None
                    else c.execute("SELECT * FROM wall_projects"))
            return located_record(_projects(rows))

    def view(self, project, actor, bindings, *, block=None):
        """A board or card only needs this viewer's jobs and exact binding keys.

        Older discussion records have a binding key but no project/block columns.
        """
        with database().database.snapshot() as c:
            jobs = _jobs(c, project=project, actor=actor, block=block)
            rows = c.execute("SELECT * FROM wall_discussions WHERE binding_key=ANY(%s)",
                             (list(bindings),)) if bindings else ()
            discussions = {row["binding_key"]: {k: v for k, v in dict(row).items()
                                                 if k != "binding_key" and v is not None} for row in rows}
        return located_record({"jobs": jobs, "discussions": discussions})

    def active_jobs(self, project, *, actor=None, job_id=None, block=None):
        with database().read() as c:
            return list(located_record(_jobs(c, job_id, project=project, actor=actor, block=block,
                                              active=True)).values())

    def enqueue(self, job):
        with self.transaction() as c:
            current = _jobs(c, project=job["project"], actor=job["actor"], block=job["block"],
                            action=job["action"], active=True)
            if current:
                return located_record(next(iter(current.values())))
            _save(c, "jobs", job["id"], job)
            return job

    def bind(self, key, identity):
        with self.transaction() as c:
            _save(c, "discussions", key, identity)

    def cleanup(self, project):
        with database().read() as c:
            return cleanup_tasks.active(c, project)

    def release_state(self, project):
        """Retain workers referenced by other live cards, across all project actors."""
        with database().database.snapshot() as c:
            jobs = c.execute(f"""SELECT w.id,w.project,w.block,w.resident_id,w.result_block_ids
                                 FROM wall_jobs w JOIN {job_tasks.table()} t
                                 ON t.kind=%s AND t.task_id=w.id WHERE w.project=%s""", (job_tasks.KIND, project))
            return {"jobs": {row["id"]: dict(row) for row in jobs},
                    "resident_cleanup": cleanup_tasks.active(c, project)}

    def read(self):
        with database().database.snapshot() as c:
            return located_record({
                "jobs": _jobs(c),
                "projects": _projects(read_rows(c, "wall_projects")),
                "discussions": {r["binding_key"]: {k: v for k, v in r.items()
                                                     if k != "binding_key" and v is not None}
                                for r in read_rows(c, "wall_discussions")},
                "resident_cleanup": cleanup_tasks.active(c),
            })

    def save_changes(self, connection, before, after):
        """Only rows in the caller's locked selection participate in the diff."""
        for name in ("projects", "jobs", "discussions"):
            previous, current = before.get(name, {}), after.get(name, {})
            if removed := previous.keys() - current.keys():
                table = "wall_" + name
                key = next(iter(TABLES[table]))
                connection.execute(f"DELETE FROM {table} WHERE {key}=ANY(%s)", (sorted(removed),))
            for identity, item in current.items():
                if item != previous.get(identity):
                    _save(connection, name, identity, item, previous.get(identity))
