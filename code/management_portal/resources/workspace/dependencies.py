"""Resource transactions for selecting active Workspace dependencies during creation."""
from ..errors import WorkspaceRetired
from .store import get_workspace_store


def matches_creation(row, *, key, resource_id, actor, scope_id, payload):
    return row and (
        row["operation_id"], row["resource_id"], row["actor"], row["scope_id"], row["payload"]
    ) == (key, resource_id, actor, scope_id, payload)


def require_active_workspaces(workspace_ids, *, connection, allow_unregistered=False):
    """Take the retirement lock before checking the rows a binding can publish."""
    identities = sorted(set(workspace_ids))
    if not identities:
        return
    if not connection.in_transaction:
        raise RuntimeError("Workspace dependency validation requires the owner transaction")
    workspaces = get_workspace_store()
    workspaces.cleanup.lock(connection)
    from ..deleted_identity_boundary import reject_deleted
    from management_common.portal.database import _database_schema
    try:
        reject_deleted(connection,_database_schema("resource_registry"),identities)
    except PermissionError as error:
        raise WorkspaceRetired() from error
    rows = connection.execute(
        f"SELECT workspace_id FROM {workspaces.table} WHERE workspace_id=ANY(%s) "
        "ORDER BY workspace_id FOR SHARE",
        (identities,),
    ).fetchall()
    if not allow_unregistered and len(rows) != len(identities):
        raise WorkspaceRetired()


def active_workspace_dependencies(workspace_ids):
    ids = tuple(sorted(set(workspace_ids)))
    with get_workspace_store().database.transaction() as connection:
        require_active_workspaces(ids, connection=connection)
    return ids
