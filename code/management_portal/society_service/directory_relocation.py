"""Compose resource and Society directory owners without upward dependencies.

Registration callbacks participate in the move journal's transaction. Execution
users belong to Resident lifecycle; native Git/Provider mechanics belong to the
resource owner. Recovery uses the same admission check as normal completion.
"""
from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_common.directory.move_store import DirectoryMoveStore
from management_portal.resources import directory_move_owner
from . import directory_execution_admission, handoff_location_storage
from .resident.lifecycle_domain import require_idle_directory
from .state_store import get_lineage_data_store


def require_workspace_move_dependencies(workspace_ids, *, connection):
    """Caller holds the directory queue lock for the complete affected registration set."""
    from .workspace_dependencies import pending_workspace_dependency
    ids = sorted(set(workspace_ids))
    if not ids or not connection.in_transaction:
        raise ValueError('Workspace move requires registrations and their owner transaction')
    for workspace_id in ids:
        if pending_workspace_dependency(workspace_id, connection=connection) != 'independent':
            raise ValueError('Pending Workspace use or incomplete dependency evidence prevents this move')


def relocate_nested(connection, source, target, *, workspace_ids=()):
    """Enlist all current directory references in the caller's transaction."""
    directory_move_owner.relocate_nested(connection, source, target)
    handoff_location_storage.relocate_references(connection, source, target, workspace_ids=workspace_ids)


def reconcile_dependencies(source, target):
    """Keep execution admission closed while checking users and native state."""
    with directory_execution_admission.authority():
        return _reconcile_dependencies(source, target)


def _reconcile_dependencies(source, target):
    require_idle_directory(source, target)
    from management_common.workspace_venv_relocation import reconcile_moved_workspaces
    reconcile_moved_workspaces(source, target)
    return directory_move_owner.reconcile_dependencies(source, target)


def move_idle_directory(source, target, *, owner_id, actor, database, update, operation_id):
    """Move an owned directory; hold execution admission exactly once."""
    with directory_execution_admission.authority():
        require_idle_directory(source, target)
        return DirectoryMoveStore().move(source, target, owner_id=owner_id, actor=actor,
            terminate=require_idle_directory, database=database, update=update,
            dependencies=_reconcile_dependencies, operation_id=operation_id)


def recover_pending_moves():
    """Portal System retries durable journals through the ordinary completion owner."""
    return DirectoryMoveStore().recover(dependencies=reconcile_dependencies)


def rewrite_project_database(change, rewriter, *, apply):
    """Enlist Project records, Society projections and Handoff references in one transaction."""
    from .business_fact_views import rename_project_projections
    from management_portal.resources.project_rename import rewrite_database
    database = get_lineage_data_store().database
    with (database.transaction() if apply else database.snapshot()) as connection:
        if apply:
            from management_common.directory.dependencies import prepare_write
            # Directory moves enter with this lock. ID-only renames need the
            # same fence before changing Society or Project associations.
            get_directory_cleanup_store().lock(connection)
            prepare_write(connection)
        from .principal_hierarchy import rename_project_scopes
        scopes = rename_project_scopes(connection, change.old_id, change.new_id, apply=apply) if change.renames_id else []
        result = rewrite_database(change, rewriter, apply=apply,
            preserve_tables=handoff_location_storage.location_tables())
        if change.renames_id:
            for table, predicate in (
                ('lineages', 'deleted_at IS NULL'),
                ('project_lineage_entries', 'EXISTS (SELECT 1 FROM lineages l '
                 'WHERE l.lineage_id=t.lineage_id AND l.deleted_at IS NULL)'),
            ):
                where = f'project_id=%s AND ({predicate})'
                if apply:
                    count = connection.execute(f'UPDATE {table} t SET project_id=%s WHERE {where}',
                                               (change.new_id, change.old_id)).rowcount
                else:
                    count = connection.execute(f'SELECT count(*) FROM {table} t WHERE {where}',
                                               (change.old_id,)).fetchone()[0]
                if count:
                    result.tables['society.' + table] = count
        if change.renames_id:
            projections = rename_project_projections(connection, change.old_id, change.new_id, apply=apply)
            for collection, ids in projections.items():
                result.registry.setdefault(collection, set()).update(ids)
            if projections:
                table = 'resource_registry.discovery_descriptors'
                result.tables[table] = result.tables.get(table, 0) + sum(map(len, projections.values()))
        if scopes:
            result.tables['society.residents'] = len(scopes)
            if apply:
                # A queued/leased publication is current work, not a historical
                # source receipt. Fence it with the renamed canonical record.
                from .lineage.data_residents import resident_select, residents_from_rows
                from .lineage.data_projection_outbox import ResidentProjectionOutbox
                from . import publication_tasks as tasks
                rows = connection.execute(resident_select(
                    f"WHERE r.resident_id=ANY(%s) AND EXISTS (SELECT 1 FROM {tasks.table()} o "
                    f"WHERE o.kind=%s AND o.state IN {tasks.ACTIVE} AND o.subject=r.resident_id)"),
                    (scopes, tasks.PROJECTION)).fetchall()
                for record in residents_from_rows(connection, rows):
                    ResidentProjectionOutbox.enqueue(connection, record['resident_id'], record)
        if apply and (change.renames_id or change.moves):
            from .directory_owner import record_lineage_directory
            rows = connection.execute(
                'SELECT lineage_id,project_id FROM lineages WHERE project_id=%s AND deleted_at IS NULL '
                'ORDER BY lineage_id', (change.new_id,),
            ).fetchall()
            for row in rows:
                record_lineage_directory(connection, row['lineage_id'], row['project_id'],
                                         include_residents=True)
        if apply and change.moves:
            handoff_location_storage.relocate_references(connection, change.old_root, change.new_root)
        return result


def relocate_area(source, target):
    """Finish a stopped area move after its manifest switches to the new root.

    Area references already resolve at the destination. Legacy absolute current
    references still enlist the same resource and Society storage owners.
    """
    with directory_execution_admission.authority():
        require_idle_directory(source, target)
        get_lineage_data_store().database.write(lambda c: relocate_nested(c, source, target))
        return _reconcile_dependencies(source, target)
