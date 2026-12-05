"""Project and update registered Workspaces inside the Resident transaction."""
from __future__ import annotations

from typing import Any, Iterable, Mapping
from management_common.text_values import unique_texts


def paths_from_rows(ids, rows, *, include_deleted):
    missing = set(ids) - rows.keys()
    if not include_deleted:
        missing.update(wid for wid, row in rows.items() if row['status'] == 'deleted')
    if missing:
        if include_deleted:
            raise KeyError('Workspace registration does not exist')
        raise KeyError('Missing or deleted Workspace: ' + ', '.join(sorted(missing)))
    return {wid: '' if row['status'] == 'deleted' else row['path'] for wid, row in rows.items()}


def registered_paths(workspace_ids: Iterable[object], *, connection, include_deleted=False):
    from management_portal.resources.workspace.store import get_workspace_store

    ids = unique_texts(workspace_ids)
    if not ids:
        return {}
    rows = get_workspace_store().rows(ids, connection=connection, include_deleted=include_deleted)
    return paths_from_rows(ids, rows, include_deleted=include_deleted)


def ensure_workspaces(record: Mapping[str, Any], *, connection: Any) -> None:
    """Commit Workspace rows with their owning Resident and usage relationships."""
    from management_portal.resources.workspace.store import get_workspace_store, canonical_path
    from .workspace_storage import normalize_bindings
    from ..creation_intents import current_directory_creation
    store = get_workspace_store()
    own_id = record['owned_workspace_id']
    own = record['owned_workspace']
    if own['workspace_id'] != own_id:
        raise ValueError('Resident owned Workspace identity mismatch')
    if own.get('status') == 'deleted':
        row = store.rows([own_id], connection=connection, include_deleted=True).get(own_id)
        if row is None or row['status'] != 'deleted' or (row.get('owner_id') and row['owner_id'] != record['resident_id']) or own.get('path'):
            raise ValueError('Resident deleted Workspace projection differs from its registration')
    else:
        store.ensure(own_id, canonical_path(own['path']), connection=connection, move=True,
                     owner_id=record['resident_id'],
                     operation_id=current_directory_creation() or None)
    normalize_bindings(record['workspace_bindings'])
    for binding in sorted(record['workspace_bindings'], key=lambda item: item['workspace_id']):
        if binding['workspace_id'] == own_id:
            raise ValueError('Owned Workspace cannot also be a usage binding')
        store.ensure(binding['workspace_id'], binding['path'], connection=connection)
