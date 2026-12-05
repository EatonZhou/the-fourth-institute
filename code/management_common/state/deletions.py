"""Permanent object deletion identities and transactionally scheduled owner cleanup."""

from contextlib import contextmanager
from contextvars import ContextVar

from management_common.postgres.database import row_mapping
from management_common.portal.database import _database_schema
from management_common.tasks import store

from management_common.tasks.kinds import SERVICES, cleanup_kind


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


def cleanup_kinds():
    return [cleanup_kind(service) for service in SERVICES]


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


def lock_identity(conn, resource_id):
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
    lock_identity(conn, resource_id)
    inserted = bool(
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

    if not inserted:
        # An owner can supply more facts before the admission transaction commits.
        # Savepoint inserts have a later subtransaction xmin. A visible row with
        # an in-progress xmin belongs to this transaction. age() also handles XID wrap.
        # A replay leaves the original generation and its cleanup work intact.
        conn.execute(f"""UPDATE {table()} d SET
            title=coalesce(nullif(%s,''),title), parent_id=coalesce(nullif(%s,''),parent_id),
            project_id=coalesce(nullif(%s,''),project_id), owner_id=coalesce(nullif(%s,''),owner_id),
            deleted_at=coalesce(%s,deleted_at)
            WHERE kind=%s AND resource_id=%s AND cause=%s AND deleted_by=%s
              AND (d.xmin=pg_current_xact_id()::xid OR CASE WHEN age(d.xmin)<0 THEN
                  pg_xact_status((pg_current_xact_id()::text::numeric-age(d.xmin))::text::xid8)='in progress'
                  ELSE false END)""",
            (title, parent_id, project_id, owner_id, deleted_at, kind, resource_id, cause, deleted_by))
    return inserted


def restore_timestamp(conn, kind, resource_id, *, cause, deleted_at):
    """Fill a missing historical instant for one generation in a maintenance transaction."""
    if deleted_at is None:
        raise ValueError("Missing deletion timestamp")
    updated = conn.execute(f"""UPDATE {table()} SET deleted_at=%s
        WHERE kind=%s AND resource_id=%s AND cause=%s AND deleted_at IS NULL
        RETURNING deleted_at""", (deleted_at, kind, resource_id, cause))
    return row_mapping(updated, updated.fetchone())


def get(conn, kind, resource_id):
    row = conn.execute(
        f"SELECT * FROM {table()} WHERE kind=%s AND resource_id=%s", (kind, resource_id)
    )
    return row_mapping(row, row.fetchone())


def release_for_reuse(conn, kind, resource_id):
    """Release an eligible identity after its original cleanup and allocation are complete."""
    from management_common.tasks.schema import task_table
    from management_common.postgres.database import row_values
    from management_common.resource.lifecycle import LifecycleStore

    if kind not in ("project", "article"):
        raise ValueError("Object kind does not permit identity reuse")
    lock_identity(conn, resource_id)
    row = get(conn, kind, resource_id)
    if not row:
        return False
    tasks = task_table()
    jobs = conn.execute(
        f"SELECT state,payload FROM {tasks} WHERE kind=ANY(%s) AND task_id=%s FOR SHARE",
        (cleanup_kinds(), row["cause"]),
    ).fetchall()
    if len(jobs) != 1:
        raise ValueError("Deletion has no unique completed cleanup")
    job = jobs[0]
    state, payload = row_values(job)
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
        LifecycleStore().prepare_name_reuse(resource_id, connection=conn, allow_current=False)
    return bool(
        conn.execute(
            f"DELETE FROM {table()} WHERE kind=%s AND resource_id=%s AND cause=%s",
            (kind, resource_id, row["cause"]),
        ).rowcount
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
        kind=cleanup_kind(service),
        task_id=cause,
        payload={"objects": objects, "steps": declared, "routes": routes},
        actor=actor,
        subject=subject,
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


def run_cleanup(cause, payload):
    from .cleanup_rpc import dispatch

    job = store.current_attempt()
    if not job or job["task_id"] != cause or job["kind"] != cleanup_kind(job["owner_service"]):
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


def register_handlers(service, register):

    register(
        cleanup_kind(service),
        run_cleanup,
        _expired_cleanup,
    )
