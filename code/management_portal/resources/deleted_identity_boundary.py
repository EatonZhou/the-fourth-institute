"""Reject reuse of deleted resource identities at canonical write boundaries."""

from management_common.portal.database import portal_database


def resource_kind(resource_id):
    from management_common.resource.identity import get_resource_type_registry

    try:
        return get_resource_type_registry().parse(resource_id).resource_type
    except ValueError:
        # Resource operations also accept project names without a typed ID.
        return "project"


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
    if (
        collection in {"resident", "lineage", "workbench", "family"}
        and document.get("status") != "deleted"
    ):
        reject_deleted(connection, schema, [resource_id], kind=collection)
