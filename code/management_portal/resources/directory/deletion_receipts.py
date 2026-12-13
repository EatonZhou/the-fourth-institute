"""Deletion markers and frozen directory plans in the owner's transaction."""
from management_common.postgres.database import row_values
from management_common.state import deletions
from management_common.tasks import store
from management_common.tasks.kinds import cleanup_kind
from management_common.tasks.schema import task_table


def record_removal(conn, kind, resource_id, *, actor, title="", parent_id="", owner_id="", project_id="", deleted_at=None, cleanup=None):
    from management_portal.hatg.kernel import current_instruction_id
    active=deletions.current_operation()
    service=active[0] if active else "ResourceService"
    cause=(active[1] if active else current_instruction_id()) or conn.execute("SELECT 'resource-delete:'||pg_current_xact_id()::text AS cause").fetchone()["cause"]
    if not deletions.record(conn,kind,resource_id,cause=cause,deleted_by=actor,title=title,parent_id=parent_id,
                            owner_id=owner_id,project_id=project_id,deleted_at=deleted_at):
        return
    item=dict(kind=kind,resource_id=resource_id,title=title,parent_id=parent_id,owner_id=owner_id,project_id=project_id)
    if cleanup:
        item["cleanup"] = cleanup
    routes=deletions.routes_for((kind,))
    steps=list(routes)
    # Freeze the complete cascade in the deleting transaction. Only a row created
    # by this transaction may grow; a committed operation cannot acquire new victims.
    task_kind = cleanup_kind(service)
    admitted = store.Match(actor=actor, admitted_here=True)
    job = store.locked_task(conn, task_kind, cause, match=admitted)
    if job:
        payload = job["payload"]
        combined = {"objects": [*payload["objects"], item],
                    "steps": sorted(set(payload["steps"]).union(routes)),
                    "routes": {**payload["routes"], **routes}}
        store.record(conn, task_kind, cause, match=admitted, merge={"payload": combined}, touch=False)
    else:
        deletions.enqueue_cleanup(conn,service,cause,objects=[item],steps=steps,actor=actor,subject=resource_id)


def directory_plan(conn, identity):
    jobs = task_table()
    row = conn.execute(
        f"""SELECT payload->'directories'->%s AS retirement FROM {jobs}
        WHERE task_id IN (SELECT cause FROM {deletions.table()} WHERE resource_id=%s) AND (payload->'directories') ? %s
          AND kind=ANY(%s)""",
        (
            identity,
            identity,
            identity,
            deletions.cleanup_kinds(),
        ),
    ).fetchone()
    return (
        None
        if row is None
        else row_values(row)[0]
    )


def freeze_directory(conn, identity, root, plan):
    """Enlist the paths and their protections only while the delete transaction owns the task."""
    jobs = task_table()
    frozen = {"root": root, "plan": plan}
    row = _directory_task(conn, identity, jobs)
    changed = 0
    if row is not None:
        kind, task_id, directories = row
        if identity not in directories:
            changed = store.record(conn, kind, task_id, match=store.Match(admitted_here=True), touch=False,
                                   merge={"payload": {"directories": {**directories, identity: frozen}}})
    if changed != 1 and directory_plan(conn, identity) != frozen:
        raise ValueError("Directory plan conflicts with the committed deletion")


def _directory_task(conn, identity, jobs):
    cursor = conn.execute(f"""SELECT j.kind,j.task_id,coalesce(j.payload->'directories','{{}}'::jsonb) AS directories
        FROM {jobs} j JOIN {deletions.table()} d ON d.cause=j.task_id WHERE d.resource_id=%s AND j.kind=ANY(%s)
        AND j.state='queued' AND j.attempts=0 AND j.xmin=pg_current_xact_id()::xid FOR UPDATE OF j""",
        (identity, deletions.cleanup_kinds()))
    rows = cursor.fetchall()
    if len(rows) > 1:
        raise ValueError("Multiple pending directory tasks for one deletion")
    if not rows:
        return None
    row = rows[0]
    return row_values(row)
