"""Resource registrations and native dependencies enlisted by directory moves.

Workspace rows and the resource registry's declared directory entries remain
their sole path authorities. Identity/graph changes are supplied by the caller.
"""
from pathlib import Path

from management_common.instance.locations import located_path
from management_common.directory.paths import cleanup_location, cleanup_path


def independent_workspace_at(path, *, connection) -> dict:
    """Observe one exact, live, self-owned root through the caller's connection.

    No Store construction, schema installation or locks: this is a planning
    observation, not authorization or proof that nested resources are idle.
    The move owner must revalidate its snapshot in the commit transaction.
    Real-path aliases with multiple identities are ambiguous even when only
    one identity is self-owned. Missing tables/columns remain database errors.
    """
    from management_common.database.time import decode_times
    from management_common.directory.paths import location_key
    from management_common.portal.database import _database_schema
    from management_portal.resources.workspace_store import canonical_path

    key = location_key(Path(canonical_path(path)))
    table = f'"{_database_schema("workspace")}".workspaces'
    rows = connection.execute(
        f'SELECT workspace_id,owner_id,updated_at,path FROM {table} WHERE deleted_at IS NULL'
    ).fetchall()
    matches = [row for row in rows
               if location_key(Path(canonical_path(located_path(row['path'])))) == key]
    if len(matches) != 1 or matches[0]['owner_id'] != matches[0]['workspace_id']:
        raise ValueError('Directory requires one unambiguous active self-owned Workspace root')
    row = decode_times(matches[0], ('updated_at',))
    return {**row, 'path': located_path(row['path'])}


def workspace_paths(ids, *, connection) -> dict:
    """Read active registered paths; omit unknown/deleted IDs, never install.

    The supplied Portal connection determines the transaction. Even an empty
    request checks the schema, so an unavailable registry is not an empty one.
    """
    from management_common.portal.database import _database_schema

    table = f'"{_database_schema("workspace")}".workspaces'
    rows = connection.execute(
        f'SELECT workspace_id,path FROM {table} WHERE workspace_id=ANY(%s) AND deleted_at IS NULL',
        (list(dict.fromkeys(ids)),),
    ).fetchall()
    return {row['workspace_id']: located_path(row['path']) for row in rows}


def overlapping_workspaces(path, *, connection) -> list[dict]:
    """Observe all active real-path parent/equal/child roots, in ID order.

    Native case policy is evaluated for this read only. Return each identity
    and its registered absolute path, even when multiple IDs alias one root.
    This is not a reservation, permission check or proof of move readiness;
    the committing owner must recheck the complete scope under its locks.
    Missing schema and unresolvable path evidence remain errors, not absence.
    """
    from management_common.database.time import decode_times
    from management_common.directory.paths import DirectoryComparison
    from management_common.portal.database import _database_schema
    from management_portal.resources.workspace_store import canonical_path

    target = Path(canonical_path(path))
    comparison = DirectoryComparison()
    table = f'"{_database_schema("workspace")}".workspaces'
    rows = connection.execute(
        f'SELECT workspace_id,owner_id,updated_at,path FROM {table} '
        'WHERE deleted_at IS NULL ORDER BY workspace_id'
    )
    result = []
    for row in rows:
        registered_path = located_path(row['path'])
        if comparison.overlaps(target, Path(canonical_path(registered_path))):
            result.append({**decode_times(row, ('updated_at',)), 'path': registered_path})
    return result


def workspace_move_target(project_id, workspace_id, *, connection) -> Path:
    """Read the registered Project root and derive its independent-Workspace slot.

    This observation neither creates directories nor authorizes a move. The
    committing owner rechecks Project/Workspace permissions, versions, path
    conflicts and Society dependencies under the directory queue lock.
    """
    from management_common.portal.database import _database_schema
    from management_common.resource.identity import get_resource_type_registry
    from management_portal import project_registry
    from management_portal.resources.registry_store import RegistryWriter

    if not isinstance(workspace_id, str) or workspace_id != workspace_id.strip():
        raise ValueError('Move target requires a canonical Workspace ID')
    get_resource_type_registry().validate(workspace_id, 'workspace')
    if not isinstance(project_id, str) or not project_registry.PROJECT_ID.fullmatch(project_id):
        raise ValueError('Move target requires a valid Project ID')
    schema = _database_schema('resource_registry')
    if connection.execute(f'SELECT 1 FROM "{schema}".deleted_identities WHERE resource_id=%s',
                          (project_id,)).fetchone() is not None:
        raise KeyError('Move target Project not found')
    # Construct only the transaction adapter; get() executes SELECT and does
    # not call the Store initializer or Project load()'s write/cache path.
    document = RegistryWriter(connection, (project_registry.COLLECTION,), schema).get(
        project_registry.COLLECTION, project_registry.DOCUMENT_ID)
    if document is None:
        raise KeyError('Move target Project not found')
    document = project_registry._only_known_fields(project_registry._normalized(document))
    matches = [item for item in document['projects'] if item.get('id') == project_id]
    if not matches:
        raise KeyError('Move target Project not found')
    if len(matches) != 1:
        raise ValueError('Move target Project is ambiguous')
    root = project_registry.runtime_path(matches[0].get('path'))
    if root is None or not root.is_absolute() or root == root.parent:
        raise ValueError('Move target Project requires an absolute registered directory')
    return root / 'workspaces' / workspace_id


class WorkspaceMoveParticipant:
    """Compose resource location authority with Society's binding authority."""

    @staticmethod
    def select(row, *, connection):
        from management_common.directory.paths import cleanup_path
        return tuple(sorted({entry['workspace_id']
            for field in ('source', 'target')
            for entry in overlapping_workspaces(cleanup_path(row[field]), connection=connection)}))

    @staticmethod
    def prepare(operation_id, identities, *, connection):
        from management_portal.society_service.workspace_dependencies import prepare_workspace_move_scope
        return prepare_workspace_move_scope(operation_id, identities, connection=connection)

    @staticmethod
    def verify(operation_id, *, connection, identities):
        from management_portal.society_service.workspace_dependencies import verify_workspace_move_scope
        return verify_workspace_move_scope(operation_id, connection=connection, workspace_ids=identities)

    @staticmethod
    def finish(operation_id, *, connection, read_journal):
        from management_portal.society_service.workspace_dependencies import finish_workspace_move_scope
        return finish_workspace_move_scope(operation_id, connection=connection, read_journal=read_journal)


from management_common.directory.move_store import register_move_participant
register_move_participant('workspace', WorkspaceMoveParticipant)


def relocated(value, source, target):
    if not value or not Path(located_path(value)).is_absolute():
        return value
    path = cleanup_path(value)
    if path.is_relative_to(source):
        return cleanup_location(target / path.relative_to(source))
    return value


def relocate_nested(connection, source, target):
    from management_common.directory.dependencies import prepare_write
    prepare_write(connection)
    from management_common.directory.retention import relocate_artifacts
    from management_common.directory.move_store import relocate_pending_cleanup
    from management_portal.resources.workspace_store import get_workspace_store
    from management_portal.resources.directory_registrations import COLLECTIONS, locations
    from management_portal.resources.registry_store import get_registry_store
    workspace = get_workspace_store()
    workspace.cleanup.lock(connection)
    rows = connection.execute(f'SELECT workspace_id,path FROM {workspace.table} WHERE deleted_at IS NULL FOR UPDATE').fetchall()
    for row in rows:
        path = relocated(row['path'], source, target)
        if path != row['path']:
            workspace.cleanup.assert_available(located_path(path), connection=connection)
            connection.execute(f'UPDATE {workspace.table} SET path=%s,updated_at=GREATEST(clock_timestamp(),'
                               "updated_at+interval '1 microsecond') WHERE workspace_id=%s", (path, row['workspace_id']))
            workspace.refresh_directory_dependency(row['workspace_id'], connection=connection)
    registry = get_registry_store()
    with registry.writer(*COLLECTIONS, connection=connection) as writer:
        for collection in COLLECTIONS:
            for resource_id, document in writer.documents(collection).items():
                changed = False
                for entry in locations(collection, document):
                    path = relocated(entry['path'], source, target)
                    if path != entry['path']:
                        entry['path'] = path
                        changed = True
                # Canonical location is the selected entry in these owner
                # documents; update it using the same transformation.
                for field in ('canonical_checkout', 'canonical_root'):
                    if document.get(field):
                        path = relocated(document[field], source, target)
                        changed |= path != document[field]
                        document[field] = path
                if changed:
                    writer.put(collection, resource_id, document)
    relocate_artifacts(connection, lambda value: relocated(value, source, target))
    relocate_pending_cleanup(connection, lambda value: relocated(value, source, target))


def reconcile_dependencies(source, target):
    from management_portal.provider_session_relocation import relocate_provider_sessions
    result = relocate_provider_sessions(source, target)
    if result['errors'] or result['conflicts']:
        raise RuntimeError('Provider working-directory relocation is pending: ' + str(result['errors'] + result['conflicts']))
    repair_git_worktrees(source, target)
    return result


def repair_git_worktrees(source, target):
    """Repair only Git's declared pointers, including a worktree's external backlink."""
    import os
    def rewrite(pointer):
        if pointer.is_symlink() or not pointer.is_file():
            return
        text = pointer.read_text(encoding='utf-8')
        value = text.removeprefix('gitdir: ').strip()
        path = Path(value)
        if not path.is_absolute():
            return
        mapped = target / path.relative_to(source) if path.is_relative_to(source) else path
        if mapped != path:
            pointer.write_text(('gitdir: ' if text.startswith('gitdir: ') else '') + str(mapped) + '\n', encoding='utf-8')
    for root, directories, files in os.walk(target, followlinks=False):
        here = Path(root)
        directories[:] = [name for name in directories if not (here / name).is_symlink()]
        if '.git' in files:
            pointer = here / '.git'
            if pointer.is_symlink():
                raise ValueError('Git worktree pointer must not be a symlink')
            rewrite(pointer)
            text = pointer.read_text(encoding='utf-8').strip()
            if not text.startswith('gitdir: '):
                raise ValueError('Invalid Git worktree pointer: ' + str(pointer))
            admin = Path(text[len('gitdir: '):])
            if not admin.is_absolute():
                admin = (here / admin).resolve()
            if not (admin / 'gitdir').is_file():
                raise FileNotFoundError('Git worktree backlink is missing: ' + str(admin))
            backlink = admin / 'gitdir'
            before = Path(backlink.read_text(encoding='utf-8').strip())
            if before.is_absolute() and not before.is_relative_to(source) and before != pointer:
                # The forward pointer proves the selected admin record. For an
                # older alias additionally prove Git's common-dir relationship;
                # an existing other worktree is never an alias we may steal.
                common_file = admin / 'commondir'
                if (admin.resolve() != admin or backlink.is_symlink() or not common_file.is_file()
                        or common_file.is_symlink()):
                    raise ValueError('Unproven Git worktree admin relationship')
                common = (admin / common_file.read_text(encoding='utf-8').strip()).resolve()
                if admin.parent != common / 'worktrees' or not (common / 'HEAD').is_file():
                    raise ValueError('Unproven Git common directory')
                if before.exists() or before.is_symlink():
                    raise FileExistsError('Git backlink belongs to an existing other worktree')
                backlink.write_text(str(pointer) + '\n', encoding='utf-8')
            else:
                rewrite(backlink)
        if here.name == '.git':
            for pointer in here.glob('worktrees/*/gitdir'):
                rewrite(pointer)
                worktree = Path(pointer.read_text(encoding='utf-8').strip())
                rewrite(worktree)
