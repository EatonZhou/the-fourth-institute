"""Retry Project-owned effects from the deletion receipt, without reauthorization.

The identity owner creates the pending marker in its deletion transaction.
Maintenance and the foreground share this worker; no paths or threads are owned
here. Each feature owns its relation mutation and each effect is idempotent.
"""
from hashlib import sha256
from copy import deepcopy
from contextlib import contextmanager

from .registry_store import get_registry_store

def _job(connection, project_id):
    from management_common.state import deletions
    from management_common.tasks.schema import schema
    row = deletions.get(connection,"project",project_id)
    if not row:
        return None, None
    job = connection.execute(f"""SELECT * FROM {schema()}.tasks WHERE task_id=%s AND kind IN
        ('deletion-cleanup.society','deletion-cleanup.resource') AND payload->'project'->>'project_id'=%s""",
        (row["cause"],project_id)).fetchone()
    return row, dict(job) if job else None


def freeze(connection, project_id, project, receipt, cause):
    from management_common.state import deletions
    from management_common.tasks.schema import schema
    from psycopg.types.json import Jsonb
    from .directory.registrations import record_removal
    actor=receipt["deleted_by"]
    record_removal(connection,"project",project_id,actor=actor,title=project.get("title") or project_id,
                   deleted_at=receipt["deleted_at"],project_id=project_id)
    record=deletions.get(connection,"project",project_id)
    if record["cause"]!=cause or record["deleted_by"]!=actor:
        raise ValueError("Project deletion generation changed")
    facts={key:value for key,value in receipt.items() if key!="effects"}
    connection.execute(f"""UPDATE {deletions.table()} SET title=%s,deleted_at=%s,project_id=%s WHERE
        kind='project' AND resource_id=%s AND cause=%s AND xmin=pg_current_xact_id()::xid""",
        (project.get("title") or project_id,receipt["deleted_at"],project_id,project_id,cause))
    changed=connection.execute(f"""UPDATE {schema()}.tasks SET payload=payload||%s::jsonb WHERE
        kind='deletion-cleanup.society' AND task_id=%s AND actor=%s AND state='queued' AND attempts=0
        AND xmin=pg_current_xact_id()::xid""",(Jsonb({"project":facts,"effects":[name for name,_ in _effects()]}),cause,actor))
    if changed.rowcount!=1:
        raise ValueError("Committed project cleanup cannot acquire a new generation")


def receipt_for_actor(project_id, actor):
    from management_portal.resources import project_registry
    if not actor:
        return None
    registry=get_registry_store()
    with registry.database.readonly_snapshot() as conn:
        row,job=_job(conn,project_id)
        if not row or row["deleted_by"]!=actor or not job or job["actor"]!=actor:
            return None
        entry=dict(job["payload"]["project"])
        entry["effects"]={"status":{"succeeded":"complete","failed":"failed","cancelled":"cancelled"}.get(job["state"],"pending"),
                          "attempts":job["attempts"],"completed":job["progress"].get("effects",{}),
                          "errors":{"cleanup":job["last_error"]} if job["last_error"] else {}}
        return entry


def status_for_actor(project_id,actor):
    entry=receipt_for_actor(project_id,actor)
    if not entry:
        raise KeyError(project_id)
    return {**entry,"registration_status":"unregistered"}


def registration_release_complete(project_id):
    from . import project_registry
    if any(row["id"]==project_id for row in project_registry.projects_readonly()):
        return False
    with get_registry_store().database.readonly_snapshot() as conn:
        row,job=_job(conn,project_id)
        return not row or bool(job and job["state"]=="succeeded")


def _permissions(entry):
    from management_portal import permission_system
    return permission_system.unregister_resources(entry['resource_ids'])


def _avatar(entry):
    from management_portal.identity.avatar_store import scope_avatar_store, scope_subject
    scope_avatar_store().delete(scope_subject('project', entry['project_id']))


def _index(entry):
    from . import get_resource_service
    index = get_resource_service()._index()
    for resource_id in entry.get('workbench_ids', ()):
        index.project_unregistered('workbench', resource_id)
    return index.project_unregistered('project', entry['project_id'])


def _effects():
    from management_common.feature_contributions import contributions
    effects = [
        *[('relation:' + feature, lambda entry, relate=relate: relate(entry['project_id']))
          for feature, relate in contributions('project.relations')],
        ('permissions', _permissions), ('avatar', _avatar),
    ]
    claimed = {name for name, _apply in effects} | {'index'}
    for feature, callbacks in contributions('project.deletion_effects'):
        for cursor, apply in callbacks.items():
            if not isinstance(cursor, str) or not cursor or cursor in claimed:
                raise ValueError(f'Duplicate or invalid Project deletion cursor from {feature}: {cursor}')
            claimed.add(cursor)
            effects.append((cursor, apply))
    return [*effects, ('index', _index)]


@contextmanager
def exclusive(project_id):
    """Serialize a name's effects and its next creation, across transactions."""
    registry = get_registry_store()
    key = int.from_bytes(sha256((registry.database.schema + ':project-effects:' + project_id).encode()).digest()[:8], 'big', signed=True)
    with registry.database.advisory_lock(key):
        yield


def cleanup_projects(objects,cause):
    """Society's deletion task invokes the qualified Resource owner endpoint."""
    from . import get_resource_service
    from management_common.tasks import store
    job=store.current_attempt()
    entry=job["payload"].get("project")
    if entry and any(obj["resource_id"]==entry["project_id"] for obj in objects):
        result=get_resource_service().resume_project_deletion_effects(entry["project_id"],
            deleted_by=entry["deleted_by"],deleted_at=entry["deleted_at"],deletion_id=entry.get("deletion_id"))
        if result.get("status")!="complete":
            raise RuntimeError("Project cleanup lost its running generation")


def resume_deletion(project_id, *, deleted_by, deleted_at, deletion_id=None):
    from management_common.tasks import store
    registry=get_registry_store()
    with exclusive(project_id):
        with registry.database.readonly_snapshot() as conn:
            row,job=_job(conn,project_id)
        if not row or not job or row["deleted_by"]!=deleted_by or job["actor"]!=deleted_by:
            raise ValueError("Project deletion receipt belongs to another generation or actor")
        entry=job["payload"]["project"]
        if not deleted_at or entry["deleted_at"]!=deleted_at or entry.get("deletion_id")!=deletion_id:
            raise ValueError("Project deletion generation changed")
        if job["state"]!="running":
            return status_for_actor(project_id,deleted_by)["effects"]
        completed=dict(job["progress"].get("effects",{}))
        effects=dict(_effects())
        for step in job["payload"]["effects"]:
            if step in completed:
                continue
            with registry.database.transaction() as conn:
                if not store.owned_attempt(conn,job):
                    raise RuntimeError("Project deletion lost its lease")
            completed[step]=effects[step](entry)
            with registry.database.transaction() as conn:
                if not store.update_progress(conn,job,{**dict(job["progress"]),"effects":completed},force=True):
                    raise RuntimeError("Project deletion lost its lease")
        return {"status":"complete","completed":completed,"attempts":job["attempts"],"errors":{}}


def resume_scoped_deletion(project_id, *, scope_id, actor, deleted_at, deletion_id=None):
    from management_common.resource.lifecycle import LifecycleStore
    lifecycle=LifecycleStore()
    scope=lifecycle.scope(scope_id)
    if not scope or scope["actor"]!=actor or scope["state"]!="closing" or project_id not in lifecycle.pending(scope_id):
        raise ValueError("Project deletion requires the original closing allocation")
    return resume_deletion(project_id,deleted_by=actor,deleted_at=deleted_at,deletion_id=deletion_id)


def finish(contents):
    current=receipt_for_actor(contents["project_id"],contents["deleted_by"])
    result={**contents,**(current or {}),"registration_status":"unregistered"}
    result["unlinked"]={name.removeprefix("relation:"):value for name,value in
        result.get("effects",{}).get("completed",{}).items() if name.startswith("relation:")}
    return result
