"""Reject reuse of deleted resource identities at canonical write boundaries."""

from management_common.portal.database import portal_database


def resource_kind(resource_id):
    from management_common.resource.identity import get_resource_type_registry

    try:
        return get_resource_type_registry().parse(resource_id).resource_type
    except ValueError:
        # Resource operations also accept project names without a typed ID.
        return "project"


def deleted_resource_keys(keys, *, database=None):
    """Return committed deletion identities for exact (kind, id) pairs in one read."""
    keys = set(keys)
    if not keys:
        return set()
    database = database or portal_database(schema="resource_registry")
    kinds, ids = zip(*keys)
    with database.read_current() as connection:
        rows = connection.execute(
            "SELECT d.kind, d.resource_id FROM deleted_identities d "
            "JOIN unnest(%s::text[], %s::text[]) AS requested(kind, resource_id) USING(kind, resource_id)",
            (list(kinds), list(ids)),
        )
        return {(row["kind"], row["resource_id"]) for row in rows}


def reject_deleted(connection, schema, resource_ids, *, kind=None):
    table = f'"{schema}".deleted_identities'
    if (
        connection.execute("SELECT to_regclass(%s) AS name", (table,)).fetchone()[
            "name"
        ]
        is None
    ):
        return
    ids = sorted(set(resource_ids))
    if not ids:
        return
    # Keep a maintenance deletion from committing between this check and
    # the caller's write. The maintenance owner takes the exclusive lock.
    connection.execute(
        "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s || resource_id, 0)) "
        "FROM unnest(%s::text[]) WITH ORDINALITY AS ids(resource_id, position) ORDER BY position",
        (schema + ":deleted-identity:", ids),
    )
    kinds = [kind or resource_kind(rid) for rid in ids]
    row = connection.execute(
        f"SELECT d.resource_id FROM {table} d "
        "JOIN unnest(%s::text[], %s::text[]) AS wanted(kind, resource_id) USING(kind, resource_id) LIMIT 1",
        (kinds, ids),
    ).fetchone()
    if row:
        raise PermissionError(
            "Cannot write or inherit from deleted identity: " + row["resource_id"]
        )


def require_live_identities(connection, resource_ids):
    reject_deleted(
        connection, portal_database(schema="resource_registry").schema, resource_ids
    )


def require_live_identity(connection, resource_id, *, parents=()):
    require_live_identities(
        connection, [resource_id, *(parent for parent in parents if parent)]
    )


def check_registry_write(connection, schema, collection, resource_id, document):
    if collection in {"resident", "lineage", "workbench", "family"}:
        reject_deleted(connection, schema, [resource_id], kind=collection)
    elif collection == "domain_live_sources":
        reject_deleted(connection, schema, [resource_id])


def reuse(conn, kind, resource_id):
    from management_common.state import deletions
    from management_common.tasks.schema import task_table
    from management_common.postgres.database import row_values
    from management_common.resource.lifecycle import release_completed_allocation

    if kind not in ("project", "article"):
        raise ValueError("Object kind does not permit identity reuse")
    deletions._lock(conn, resource_id)
    row = deletions.get(conn, kind, resource_id)
    if not row:
        return False
    tasks = task_table()
    jobs = conn.execute(
        f"SELECT state,payload FROM {tasks} WHERE kind=ANY(%s) AND task_id=%s FOR SHARE",
        (["deletion-cleanup." + s for s in deletions.SERVICES.values()], row["cause"]),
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
        release_completed_allocation(conn, resource_id)
    return bool(
        conn.execute(
            f"DELETE FROM {deletions.table()} WHERE kind=%s AND resource_id=%s AND cause=%s",
            (kind, resource_id, row["cause"]),
        ).rowcount
    )
