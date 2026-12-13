"""Workspace dependencies and staging claims read from the creation journal."""
import json


class CreationDependencyUnknown(ValueError):
    """No complete owner evidence exists; absence must not imply independence."""


def _workspace_dependency_document(ids):
    from management_common.resource.identity import get_resource_type_registry
    if isinstance(ids, (str, bytes, dict)):
        raise ValueError('Workspace dependencies must be an iterable of Workspace IDs')
    values = list(ids)
    registry = get_resource_type_registry()
    for value in values:
        if not isinstance(value, str) or value != value.strip():
            raise ValueError('Workspace dependencies require canonical Workspace IDs')
        registry.validate(value, 'workspace')
    return {'version': 1, 'workspace_ids': sorted(set(values))}


def _workspace_dependency_ids(declaration):
    if (type(declaration) is not dict or set(declaration) - {'version', 'workspace_ids'}
            or not isinstance(declaration.get('workspace_ids'), list)):
        raise ValueError('Workspace dependency declaration requires workspace_ids array')
    ids = declaration['workspace_ids']
    if ids != _workspace_dependency_document(ids)['workspace_ids']:
        raise ValueError('Workspace dependency IDs must be unique and sorted')
    return ids


def _same_workspace_dependencies(left, right):
    if left is None or right is None:
        return left is None and right is None
    try:
        return _workspace_dependency_ids(left) == _workspace_dependency_ids(right)
    except (KeyError, TypeError, ValueError):
        return False


def creation_dependency_record(operation_id, *, connection):
    """Read one target/staging operation in the caller's transaction, without DDL.

    This is an internal owner contract, not an externally exposed journal. A
    legacy NULL declaration remains unknown. Domain readers still interpret
    their own frozen intent and final bindings; path containment is not proof.
    """
    from management_common.portal.database import _database_schema
    table = '"' + _database_schema('directory_lifecycle') + '".resource_creations'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        raise CreationDependencyUnknown('Creation dependency storage is unavailable')
    rows = connection.execute(f'SELECT operation_id,resource_id,actor,payload,scope_id,artifacts,'
        f'completed,aborted,cleanup_complete,workspace_dependencies FROM {table} '
        'WHERE operation_id=%s OR artifacts @> %s',
        (operation_id, json.dumps([{'stage_operation': operation_id}]))).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise CreationDependencyUnknown('Creation dependency operation is ambiguous')
    result = dict(rows[0])
    declaration = result['workspace_dependencies']
    if declaration is not None:
        try:
            _workspace_dependency_ids(declaration)
            valid = True
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise CreationDependencyUnknown('Creation dependency declaration is invalid')
    artifacts = result.pop('artifacts')
    if not isinstance(artifacts, list) or any(not isinstance(a, dict) for a in artifacts):
        raise CreationDependencyUnknown('Creation artifact correlation is invalid')
    stages = [a['stage_operation'] for a in artifacts if 'stage_operation' in a]
    if any(not isinstance(stage, str) or not stage for stage in stages):
        raise CreationDependencyUnknown('Creation artifact correlation is invalid')
    result['claim_operation_ids'] = sorted({result['operation_id'], *stages})
    return result


def pending_creation_workspace_dependency(workspace_id, *, connection, diagnostics=None):
    """Classify all unpublished identity dependencies, including outside paths.

    No owner initialization, payload interpretation, or hidden operation details
    escape this internal read. Unknown old declarations cannot be treated as an
    empty dependency set. A positive match takes precedence over unknown rows.
    """
    from management_common.portal.database import _database_schema
    def note(reason):
        # This bounded public diagnostic names a proof category, never an
        # operation, path, actor, or count from another owner's private state.
        item = {'source': 'resource_creation', 'reason': reason}
        if diagnostics is not None and item not in diagnostics:
            diagnostics.append(item)
    if not connection.in_transaction:
        raise RuntimeError('Creation dependency classification requires the owner transaction')
    _workspace_dependency_document([workspace_id])
    table = '"' + _database_schema('directory_lifecycle') + '".resource_creations'
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        note('schema_unavailable')
        return 'unknown'
    unknown = False
    for row in connection.execute(f'SELECT workspace_dependencies FROM {table} WHERE NOT completed AND NOT aborted'):
        declaration = row['workspace_dependencies']
        if declaration is None:
            note('missing_declaration')
            unknown = True
            continue
        try:
            _workspace_dependency_ids(declaration)
        except (KeyError, TypeError, ValueError):
            unknown = True
            note('invalid_declaration')
            continue
        if workspace_id in declaration['workspace_ids']:
            note('declared_reference')
            return 'dependent'
    return 'unknown' if unknown else 'independent'
