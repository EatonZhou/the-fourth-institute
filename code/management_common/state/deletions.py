"""Permanent object deletion identities and transactionally scheduled owner cleanup."""

from contextlib import contextmanager
from contextvars import ContextVar

from management_common.postgres.database import row_mapping
from management_common.portal.database import _database_schema
from management_common.tasks import store

from management_common.tasks.kinds import SERVICES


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
    return row_mapping(row, row.fetchone())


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


def register_handlers(service, register):

    register(
        "deletion-cleanup." + SERVICES[service],
        run_cleanup,
        _expired_cleanup,
    )
