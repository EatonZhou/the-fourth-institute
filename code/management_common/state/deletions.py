"""Permanent object deletion identities and transactionally scheduled owner cleanup."""

from contextlib import contextmanager
from contextvars import ContextVar

from management_common.portal.database import _database_schema
from management_common.tasks import store

SERVICES = {
    "Web": "web",
    "ResourceService": "resource",
    "SocietyService": "society",
    "ExecutionService": "execution",
}


_delete_operation = ContextVar("delete_operation", default=None)


@contextmanager
def operation(service, cause):
    token = _delete_operation.set((service, cause))
    try:
        yield
    finally:
        _delete_operation.reset(token)


def current_operation():
    return _delete_operation.get()


def table():
    return f'"{_database_schema("resource_registry")}".deleted_identities'


def initialize(conn):
    conn.execute(f"""CREATE TABLE IF NOT EXISTS {table()} (
        kind text NOT NULL, resource_id text NOT NULL, title text NOT NULL DEFAULT '',
        parent_id text NOT NULL DEFAULT '', project_id text NOT NULL DEFAULT '', owner_id text NOT NULL DEFAULT '',
        deleted_at timestamptz, deleted_by text NOT NULL DEFAULT '', cause text NOT NULL,
        CONSTRAINT deleted_identity_nonempty CHECK (resource_id <> ''),
        PRIMARY KEY(kind,resource_id))""")
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS deleted_identities_id ON {table()} (resource_id)"
    )


def _lock(conn, resource_id):
    # Matches the registry's live-identity check in the transaction creating a dependent.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (_database_schema("resource_registry") + ":deleted-identity:" + resource_id,),
    )


def record(
    conn,
    kind,
    resource_id,
    *,
    cause,
    deleted_by,
    title="",
    parent_id="",
    project_id="",
    owner_id="",
    deleted_at=None,
):
    if not all(
        isinstance(value, str) and value for value in (kind, resource_id, cause)
    ):
        raise ValueError("Deletion requires kind, resource identity and operation ID")
    _lock(conn, resource_id)
    return bool(
        conn.execute(
            f"""INSERT INTO {table()}
        (kind,resource_id,title,parent_id,project_id,owner_id,deleted_at,deleted_by,cause)
        VALUES (%s,%s,%s,%s,%s,%s,coalesce(%s,statement_timestamp()),%s,%s)
        ON CONFLICT(kind,resource_id) DO NOTHING""",
            (
                kind,
                resource_id,
                title,
                parent_id,
                project_id,
                owner_id,
                deleted_at,
                deleted_by,
                cause,
            ),
        ).rowcount
    )


def get(conn, kind, resource_id):
    row = conn.execute(
        f"SELECT * FROM {table()} WHERE kind=%s AND resource_id=%s", (kind, resource_id)
    )
    names = [column.name for column in row.description]
    value = row.fetchone()
    return (
        dict(zip(names, value))
        if isinstance(value, tuple)
        else dict(value)
        if value
        else None
    )


def enqueue_cleanup(conn, service, cause, *, objects, actor, subject, steps=None):
    if not objects or any(
        not isinstance(o, dict) or not o.get("kind") or not o.get("resource_id")
        for o in objects
    ):
        raise ValueError("Missing frozen deletion objects")
    routes = routes_for({obj["kind"] for obj in objects})
    declared = list(routes)
    if steps is not None and list(steps) != declared:
        raise ValueError("Cleanup steps must match the installed declarations")
    return store.enqueue(
        conn,
        kind="deletion-cleanup." + SERVICES[service],
        task_id=cause,
        payload={"objects": objects, "steps": declared, "routes": routes},
        actor=actor,
        subject=subject,
    )


def reuse(conn, kind, resource_id):
    if kind not in ("project", "article"):
        raise ValueError("Object kind does not permit identity reuse")
    _lock(conn, resource_id)
    row = get(conn, kind, resource_id)
    if not row:
        return False
    tasks = f'"{_database_schema("business_tasks")}".tasks'
    jobs = conn.execute(
        f"SELECT state,payload FROM {tasks} WHERE kind=ANY(%s) AND task_id=%s FOR SHARE",
        (["deletion-cleanup." + s for s in SERVICES.values()], row["cause"]),
    ).fetchall()
    if len(jobs) != 1:
        raise ValueError("Deletion has no unique completed cleanup")
    job = jobs[0]
    state, payload = job if isinstance(job, tuple) else (job["state"], job["payload"])
    if state != "succeeded" or not any(
        o.get("kind") == kind and o.get("resource_id") == resource_id
        for o in payload.get("objects", [])
    ):
        raise ValueError("Previous deletion cleanup has not completed for this object")
    if kind == "project":
        if payload.get("project", {}).get("project_id") != resource_id:
            raise ValueError(
                "Previous project generation has no owner-confirmed receipt"
            )
        scope = f'"{_database_schema("resource_lifecycle")}"'
        allocation = conn.execute(
            f"""SELECT s.state,a.released FROM {scope}.allocations a JOIN {scope}.scopes s ON s.id=a.scope_id
            WHERE a.resource_id=%s FOR UPDATE OF a,s""",
            (resource_id,),
        ).fetchone()
        if allocation:
            state, released = (
                allocation
                if isinstance(allocation, tuple)
                else (allocation["state"], allocation["released"])
            )
            if state != "complete" or not released:
                raise ValueError("Previous project allocation scope is still open")
            conn.execute(
                f"DELETE FROM {scope}.allocations WHERE resource_id=%s", (resource_id,)
            )
    return bool(
        conn.execute(
            f"DELETE FROM {table()} WHERE kind=%s AND resource_id=%s AND cause=%s",
            (kind, resource_id, row["cause"]),
        ).rowcount
    )


def cleanup_routes():
    from management_common.feature_contributions import contributions

    routes = {}
    for name, route in contributions("state.cleanups"):
        if name in routes or route.service not in SERVICES or name.split(":")[1] != route.kind:
            raise ValueError("Invalid deletion cleanup declaration: " + name)
        routes[name] = route
    return routes


def routes_for(kinds):
    matches = set(kinds) | {"*"}
    return {name: route.service for name, route in sorted(cleanup_routes().items()) if route.kind in matches}


def steps_for(kind):
    return list(routes_for((kind,)))


def run_cleanup(cause, payload):
    from .cleanup_rpc import dispatch

    job = store.current_attempt()
    if not job or job["task_id"] != cause or job["kind"] != "deletion-cleanup." + SERVICES[job["owner_service"]]:
        raise RuntimeError("Cleanup requires the owning leased attempt")
    for name in job["payload"]["steps"]:
        with store.database().transaction() as conn:
            current = store.owned_attempt(conn, job)
            if not current:
                raise RuntimeError("Lost deletion cleanup lease")
            if name in current["progress"].get("completed", ()):
                continue
        dispatch(job, name, current["payload"]["routes"][name])
        with store.database().transaction() as conn:
            current = store.owned_attempt(conn, job)
            if not current:
                raise RuntimeError("Lost deletion cleanup lease")
            progress = current["progress"]
            completed = progress.get("completed", [])
            if name not in completed and not store.update_progress(
                conn, job, {**progress, "completed": [*completed, name]}, force=True
            ):
                raise RuntimeError("Lost deletion cleanup lease")


def _expired_cleanup(key, payload, reason):
    """The scanner records the terminal deadline on the cleanup task."""
    return None


def register_handlers(service):
    from management_portal.resources.business_tasks import register

    register(
        "deletion-cleanup." + SERVICES[service],
        run_cleanup,
        _expired_cleanup,
    )


def directory_plan(conn, identity):
    jobs = f'"{_database_schema("business_tasks")}".tasks'
    row = conn.execute(
        f"""SELECT payload->'directories'->%s AS retirement FROM {jobs}
        WHERE task_id IN (SELECT cause FROM {table()} WHERE resource_id=%s) AND (payload->'directories') ? %s
          AND kind=ANY(%s)""",
        (
            identity,
            identity,
            identity,
            ["deletion-cleanup." + s for s in SERVICES.values()],
        ),
    ).fetchone()
    return (
        None
        if row is None
        else (row[0] if isinstance(row, tuple) else row["retirement"])
    )


def freeze_directory(conn, identity, root, plan):
    """Enlist the paths and their protections only while the delete transaction owns the task."""
    jobs = f'{store.schema()}.tasks'
    frozen = {"root": root, "plan": plan}
    row = _directory_task(conn, identity, jobs)
    changed = 0
    if row is not None:
        kind, task_id, directories = row
        if identity not in directories:
            changed = store.record(conn, kind, task_id, admitted_here=True, touch=False,
                                   merge={"payload": {"directories": {**directories, identity: frozen}}})
    if changed != 1 and directory_plan(conn, identity) != frozen:
        raise ValueError("Directory plan conflicts with the committed deletion")


def _directory_task(conn, identity, jobs):
    cursor = conn.execute(f"""SELECT j.kind,j.task_id,coalesce(j.payload->'directories','{{}}'::jsonb) AS directories
        FROM {jobs} j JOIN {table()} d ON d.cause=j.task_id WHERE d.resource_id=%s AND j.kind=ANY(%s)
        AND j.state='queued' AND j.attempts=0 AND j.xmin=pg_current_xact_id()::xid FOR UPDATE OF j""",
        (identity, ["deletion-cleanup." + s for s in SERVICES.values()]))
    rows = cursor.fetchall()
    if len(rows) > 1:
        raise ValueError("Multiple pending directory tasks for one deletion")
    if not rows:
        return None
    row = rows[0]
    return (row["kind"], row["task_id"], row["directories"]) if isinstance(row, dict) else tuple(row)
