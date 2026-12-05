"""Resource transactions for selecting active Workspace dependencies during creation."""
from management_common.resource.lifecycle import current_lifecycle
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


def recoverable_workspace_dependencies(resource_id, *, actor, operation_id, payload, workspace_ids, scope_id=None):
    """A uniquely matched unfinished old allocation may finish under its original NULL."""
    from ..creation import (
        CreationDependencyUnknown, creation_dependency_record, creation_operation_key,
    )

    ids = tuple(sorted(set(workspace_ids)))
    key = creation_operation_key(actor, operation_id)
    workspaces = get_workspace_store()
    with workspaces.database.transaction() as connection:
        workspaces.cleanup.lock(connection)
        require_active_workspaces(ids, connection=connection)
        try:
            row = creation_dependency_record(key, connection=connection)
        except CreationDependencyUnknown:
            # The typed prepare path owns schema creation and rejects any old
            # NULL or conflicting row. Never choose legacy from missing proof.
            return ids
        if (row and not row["completed"] and not row["aborted"]
                and row["workspace_dependencies"] is None
                and matches_creation(row, key=key, resource_id=resource_id, actor=actor,
                                      scope_id=current_lifecycle() if scope_id is None else scope_id, payload=payload)):
            return None
    return ids
