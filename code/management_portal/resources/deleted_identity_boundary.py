"""Reject reuse of deleted resource identities at canonical write boundaries."""
from management_common.portal.database import portal_database


def reject_deleted(connection, schema, resource_ids):
    table = f'"{schema}".deleted_identities'
    if connection.execute('SELECT to_regclass(%s) AS name', (table,)).fetchone()['name'] is None:
        return
    ids = sorted(set(resource_ids))
    if not ids:
        return
    # Keep a maintenance deletion from committing between this check and
    # the caller's write. The maintenance owner takes the exclusive lock.
    connection.execute(
        "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s || resource_id, 0)) "
        "FROM unnest(%s::text[]) WITH ORDINALITY AS ids(resource_id, position) ORDER BY position",
        (schema + ':deleted-identity:', ids),
    )
    row = connection.execute(f'SELECT resource_id FROM {table} WHERE resource_id=ANY(%s) LIMIT 1', (ids,)).fetchone()
    if row:
        raise PermissionError('Cannot write or inherit from deleted identity: ' + row['resource_id'])


def require_live_identities(connection, resource_ids):
    reject_deleted(connection, portal_database(schema='resource_registry').schema, resource_ids)


def require_live_identity(connection, resource_id, *, parents=()):
    require_live_identities(connection, [resource_id, *(parent for parent in parents if parent)])


def check_registry_write(connection, schema, collection, resource_id, document):
    if collection in {'resident', 'lineage', 'workbench', 'family'} and document.get('status') != 'deleted':
        reject_deleted(connection, schema, [resource_id])
