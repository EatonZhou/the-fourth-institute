"""Persist current Handoff locations in the caller's transaction.

Workspace IDs resolve current paths; attempts and other historical facts remain
unchanged. This storage owner has no execution, authorization or move policy.
"""
from pathlib import Path
from copy import deepcopy
import json

from management_common.portal.database import _database_schema
from management_common.instance.locations import located_path, stored_location
from management_common.location_records import transform
from management_common.json_columns import json_text
from management_common.location_records import located_record
from management_portal.resources.workspace.store import get_workspace_store


def location_tables():
    """Tables exclusively rewritten by this owner, including mixed history/current JSON."""
    schema = _database_schema('society')
    return {(schema, table) for table in (
        'lineage_handoff_items', 'workspace_handoff_work', 'lineage_handoff_invocations')}


def _tables():
    schema = _database_schema('society')
    return tuple(f'"{schema}".{name}' for name in (
        'lineage_handoff_items', 'workspace_handoff_work', 'lineage_edges'))


def _current_path(workspace_id, fallback, rows):
    if workspace_id:
        return stored_location(rows[workspace_id]['path']) if workspace_id in rows else ''
    return fallback


def synchronize(connection, *, handoff_id=None, relocate=None, clear_missing=False):
    """Enlist current references in an owner transaction; retain attempt snapshots."""
    items, work, edges = _tables()
    if connection.execute('SELECT to_regclass(%s)', (items,)).fetchone()[0] is None:
        return []
    lineages = f'"{_database_schema("society")}".lineages'
    # Match the graph/runtime owners' row lock before changing their state.
    connection.execute(f'SELECT l.lineage_id FROM {lineages} l WHERE l.deleted_at IS NULL '
        f'AND EXISTS (SELECT 1 FROM {edges} e WHERE e.lineage_id=l.lineage_id '
        "AND e.edge_type='handoff' AND e.deleted_at IS NULL" +
        (' AND e.edge_id=%s' if handoff_id else '') + ') ORDER BY l.lineage_id FOR NO KEY UPDATE',
        (handoff_id,) if handoff_id else ()).fetchall()
    changed_lineages = set()
    selected = connection.execute(f'SELECT i.edge_id,i.item_id,i.source_workspace_id,i.target_workspace_id,i.source_path,'
        f'i.target_path,i.transfer_parameters_json,e.lineage_id FROM {items} i JOIN {edges} e ON e.edge_id=i.edge_id '
        'WHERE e.deleted_at IS NULL' + (' AND i.edge_id=%s' if handoff_id else '') + ' FOR UPDATE OF i',
        (handoff_id,) if handoff_id else ()).fetchall()
    progress_rows = connection.execute(f'SELECT lineage_id,edge_id,progress_json FROM {work}' +
        (' WHERE edge_id=%s' if handoff_id else '') + ' FOR UPDATE',
        (handoff_id,) if handoff_id else ()).fetchall()
    # The generic location codec traverses history too. Decode raw progress so
    # writing current paths cannot renormalize or relocate attempt snapshots.
    progress = {r['edge_id']: deepcopy(r['progress_json']) for r in progress_rows}
    ids = {r[k] for r in selected for k in ('source_workspace_id', 'target_workspace_id') if r[k]}
    for value in progress.values():
        for entry in value.get('items', []):
            ids.update(v for v in ((entry.get('target') or {}).get('workspace_id'),
                                   (entry.get('result') or {}).get('target_workspace_id')) if v)
    rows = get_workspace_store().rows(ids, connection=connection)
    receipts = []
    path_changes = []
    def mapped(value):
        return relocate(value) if relocate and value else value
    for row in selected:
        runtime = progress.get(row['edge_id'], {})
        entry = next((x for x in runtime.get('items', []) if x.get('item_id') == row['item_id']), None)
        target_ids = {v for v in (row['target_workspace_id'],
            ((entry or {}).get('target') or {}).get('workspace_id'),
            ((entry or {}).get('result') or {}).get('target_workspace_id')) if v}
        if len(target_ids) > 1:
            raise ValueError('Conflicting Handoff target Workspace identities')
        target_id = next(iter(target_ids), '')
        source_path = _current_path(row['source_workspace_id'], mapped(row['source_path']), rows)
        target_path = _current_path(target_id, mapped(row['target_path']), rows)
        if clear_missing and not target_id:
            candidates = [row['target_path'], ((entry or {}).get('target') or {}).get('path'),
                          ((entry or {}).get('result') or {}).get('target_path')]
            if any(v and (Path(located_path(v)).exists() or Path(located_path(v)).is_symlink()) for v in candidates):
                raise ValueError('Unregistered existing target requires its directory owner')
            target_path = ''
        if (source_path, target_path, target_id or row['target_workspace_id']) != (
                row['source_path'], row['target_path'], row['target_workspace_id']):
            changed_lineages.add(row['lineage_id'])
            path_changes.append({
                'edge_id': row['edge_id'], 'item_id': row['item_id'], 'source_path': source_path,
                'target_path': target_path, 'target_workspace_id': target_id or row['target_workspace_id'],
            })
        if entry is not None:
            if entry.get('target'):
                entry['target']['path'] = target_path
            if entry.get('result'):
                result = transform(entry['result'], mapped)
                if 'source_path' in result:
                    result['source_path'] = source_path
                if 'target_path' in result:
                    result['target_path'] = target_path
                entry['result'] = result
        receipts.append({'handoff_id': row['edge_id'], 'item_id': row['item_id'],
                         'source_path': source_path, 'target_workspace_id': target_id,
                         'target_path': target_path, 'previous_target_path': row['target_path']})
    if path_changes:
        connection.execute(f"""
            UPDATE {items} AS i SET source_path=p.source_path, target_path=p.target_path,
                target_workspace_id=p.target_workspace_id
            FROM jsonb_to_recordset(%s) AS p(edge_id text,item_id text,source_path text,
                                              target_path text,target_workspace_id text)
            WHERE i.edge_id=p.edge_id AND i.item_id=p.item_id
        """, (json.dumps(path_changes),))
    if relocate:
        moved_cwds = {}
        invocations = f'"{_database_schema("society")}".lineage_handoff_invocations'
        for row in connection.execute(f'SELECT edge_id,cwd FROM {invocations} WHERE cwd IS NOT NULL'
                + (' AND edge_id=%s' if handoff_id else '') + ' FOR UPDATE',
                (handoff_id,) if handoff_id else ()).fetchall():
            after = mapped(row['cwd'])
            if after != row['cwd']:
                moved_cwds[row['edge_id']] = after
        if moved_cwds:
            connection.execute(f'UPDATE {invocations} AS i SET cwd=p.value '
                               'FROM jsonb_each_text(%s) p WHERE i.edge_id=p.key', (json.dumps(moved_cwds),))
        parameters = []
        for row in selected:
            if row['transfer_parameters_json'] is not None:
                before = located_record(row['transfer_parameters_json'])
                after = transform(before, mapped)
                if after != before:
                    parameters.append({'edge_id': row['edge_id'], 'item_id': row['item_id'], 'value': after})
        if parameters:
            connection.execute(f'UPDATE {items} AS i SET transfer_parameters_json=p.value '
                               'FROM jsonb_to_recordset(%s) AS p(edge_id text,item_id text,value jsonb) '
                               'WHERE i.edge_id=p.edge_id AND i.item_id=p.item_id', (json_text(parameters),))
    progress_changes = []
    for row in progress_rows:
        value = progress[row['edge_id']]
        if value != row['progress_json']:
            changed_lineages.add(row['lineage_id'])
            progress_changes.append({'lineage_id': row['lineage_id'], 'edge_id': row['edge_id'], 'value': value})
    if progress_changes:
        connection.execute(f'UPDATE {work} AS w SET progress_json=p.value '
                           'FROM jsonb_to_recordset(%s) AS p(lineage_id text,edge_id text,value jsonb) '
                           'WHERE w.lineage_id=p.lineage_id AND w.edge_id=p.edge_id', (json.dumps(progress_changes),))
    if changed_lineages:
        connection.execute(f'UPDATE {lineages} SET runtime_revision=runtime_revision+1,'
                           'runtime_updated_at=clock_timestamp(),updated_at=clock_timestamp() '
                           'WHERE lineage_id=ANY(%s) AND deleted_at IS NULL', (sorted(changed_lineages),))
    return receipts


def relocate_references(connection, source, target, *, workspace_ids=()):
    """Discover affected edges under the move reservation, then lock just those edges."""
    from management_portal.resources.directory_move_owner import relocated
    def mapped(value):
        return relocated(value, source, target)

    items, work, edges = _tables()
    if connection.execute('SELECT to_regclass(%s)', (items,)).fetchone()[0] is None:
        return []
    ids = set(workspace_ids)
    affected = set()
    for row in connection.execute(
        f'SELECT i.edge_id,i.source_workspace_id,i.target_workspace_id,i.source_path,i.target_path,'
        f'i.transfer_parameters_json FROM {items} i JOIN {edges} e USING(edge_id) WHERE e.deleted_at IS NULL'
    ):
        parameters = located_record(row['transfer_parameters_json']) if row['transfer_parameters_json'] else {}
        if (ids.intersection((row['source_workspace_id'], row['target_workspace_id']))
                or any(mapped(row[k]) != row[k] for k in ('source_path', 'target_path'))
                or transform(parameters, mapped) != parameters):
            affected.add(row['edge_id'])
    for row in connection.execute(f'SELECT edge_id,progress_json FROM {work}'):
        for entry in located_record(row['progress_json']).get('items', []):
            current = entry.get('target') or {}
            result = entry.get('result') or {}
            if (ids.intersection((current.get('workspace_id'), result.get('target_workspace_id')))
                    or mapped(current.get('path')) != current.get('path') or transform(result, mapped) != result):
                affected.add(row['edge_id'])
                break
    invocations = f'"{_database_schema("society")}".lineage_handoff_invocations'
    for row in connection.execute(f'SELECT edge_id,cwd FROM {invocations} WHERE cwd IS NOT NULL'):
        if mapped(row['cwd']) != row['cwd']:
            affected.add(row['edge_id'])
    return [receipt for edge in sorted(affected)
            for receipt in synchronize(connection, handoff_id=edge, relocate=mapped)]
