"""Unregister Workspaces and bindings atomically with durable file cleanup."""
from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.paths import lexical_path, validate_removal
from management_common.directory.retention import enqueue_directory_cleanup
from management_common.instance.locations import located_path
from management_portal.resources.workspace.store import get_workspace_store, now


def delete_workspaces(connection, *, workspace_ids=(), paths=(), owner_ids=(), deleted_at, deleted_by,
                      preserve_resources=False):
    """An owned outer tree includes every nested registration, regardless of users.

    Deleting an owning identity also removes its directories outside this tree.
    """
    from management_portal.resources.directory.registrations import unregister_tree
    result = unregister_tree([lexical_path(located_path(str(path))) for path in paths],
        connection=connection, actor=deleted_by, workspace_ids=workspace_ids,
        owner_ids=owner_ids, deleted_at=deleted_at, preserve_resources=preserve_resources)
    return result['workspace_paths']


def unregister_workspace(workspace_id, *, connection, actor, authorize, preserve_files=False):
    store = get_workspace_store()
    row = store.lock_for_retirement(workspace_id, connection=connection)
    authorize(store.descriptor(row))
    retirement = None
    if preserve_files:
        # The FOR UPDATE above also excludes new FK bindings until commit.
        # Existing bindings, including deleted owners awaiting cleanup, remain
        # evidence of use; a redirected path must never become a cascade.
        bound = connection.execute('SELECT 1 FROM resident_workspace_bindings WHERE workspace_id=%s '
            'UNION ALL SELECT 1 FROM residents WHERE owned_workspace_id=%s LIMIT 1',
            (workspace_id, workspace_id)).fetchone()
        if bound:
            raise ValueError('Workspace still has Resident bindings; cannot preserve files on unregistration')
        from management_portal.resources.directory.registrations import retire_workspace_registration
        from ..workspace_dependencies import pending_workspace_dependency
        diagnostics = []
        dependency = pending_workspace_dependency(workspace_id, connection=connection, diagnostics=diagnostics)
        retirement = retire_workspace_registration(row, connection=connection, actor=actor,
            pending_dependency=dependency, pending_diagnostics=diagnostics)
    else:
        delete_workspaces(connection, workspace_ids=[workspace_id], deleted_at=now(), deleted_by=actor)
    from management_common.state.deletions import get
    marker = get(connection, "workspace", workspace_id)
    if not marker or marker["deleted_by"] != actor:
        raise ValueError("Missing Workspace deletion receipt for the original actor")
    from management_common.database.time import decode_times
    attributes = {'directory_cleanup': store.cleanup.status(owner_id=workspace_id, connection=connection)}
    if retirement is not None:
        attributes['directory_retirement'] = retirement
    return {'resource_id': workspace_id, 'resource_type': 'workspace', 'title': marker['title'],
            'deletion': decode_times(marker, ('deleted_at',)), 'attributes': attributes}


def remove_deleted_folder(folder, *, connection, owner_id, actor='', deleted_at=None,
                          preserve_resources=False, operation_id=None):
    """Enlist only the resource owner's safe cleanup roots in this transaction."""
    if not owner_id or connection is None:
        raise ValueError('Directory cleanup requires its owner transaction')
    folder = lexical_path(located_path(str(folder)))
    validate_removal(folder)
    queue = get_directory_cleanup_store()
    queue.lock(connection)
    from management_portal.resources.directory.registrations import unregister_tree
    result = unregister_tree([folder], owner_ids=[owner_id], connection=connection,
                             deleted_at=deleted_at or now(), actor=actor,
                             preserve_resources=preserve_resources)
    result['cleanup_ids'] = [enqueue_directory_cleanup(
        root, owner_id=owner_id, operation_id=operation_id or 'delete-folder:' + owner_id,
        actor=actor, connection=connection) for root in result['cleanup_roots']]
    return result
