"""Repair existing Lineage creation data once, on the configured Portal instance.

Run python3 scripts/migrate_lineage_creation.py --check for a read-only preview.
For a scoped maintenance window add --lineage-id ID (repeatable). Fence and
drain writers for the selected definitions and their five top-level entries,
including moves, deletion, Workspace registration and direct filesystem writers.
Normal Society persistence prepares folder entries before taking the definition
row lock. A database lock alone therefore does not establish this window.
After draining, run --apply and then --check with the same ID selection before
releasing the fence. Unrelated Lineages and PostgreSQL may remain available.
The report lists pending repairs, conflicts and descriptions without creation evidence.
Keep the ResourceService projection endpoint available during the scoped window.
A committed description with an outstanding publication is retried by --apply
without rewriting its definition. Each Lineage commits separately. Missing entries can be repaired again after interruption.
"""
import argparse
from collections import defaultdict
from contextlib import ExitStack, suppress
import json
import os
from pathlib import Path
import stat
import sys
from uuid import uuid4


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.json_columns import json_value
from management_common.portal_database import portal_database, _database_schema
from management_common.portal_paths import path as area_path
from management_portal.society_service.directory_owner import directory_metadata
from management_portal.society_service.lineage_storage import lineage_folder_for_project
from management_portal.society_service.lineage_values import _text

from management_common import secure_paths

OLD_PREFIX = '由 Lineage Workbench 创建的 Resident Lineage：'


def creation_names(connection):
    table = f'"{_database_schema("directory_lifecycle")}".society_creation_intents'
    names = defaultdict(list)
    if connection.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0] is None:
        return names
    rows = connection.execute(f"""
        SELECT snapshot#>>'{{record,lineage_id}}' AS lineage_id,
               snapshot#>>'{{record,title}}' AS title,
               snapshot#>>'{{record,resident_id}}' AS resident_id,
               request->>'personal_owner' AS personal_owner
        FROM {table} WHERE split_part(operation_id, ':', 1)='resident'
        AND snapshot->'completed'='true'::jsonb
        AND jsonb_typeof(request->'payload')='object'
        AND btrim(coalesce(request#>>'{{payload,lineage_folder_path}}',''))=''
    """).fetchall()
    for row in rows:
        title = _text(row['title'], 120) or row['resident_id']
        names[row['lineage_id']].append((title, bool(row['personal_owner'])))
    return names


def replacement(description, evidence):
    if len(evidence) == 1:
        title, personal = evidence[0]
        if title and description == OLD_PREFIX + title:
            return '' if personal else 'Resident Lineage：' + title
    return None


def folder_entries(lineage, area, folder, *, apply):
    """Open each component relative to its verified parent. Never traverse links."""

    relative = folder.relative_to(area)
    if not relative.parts or '..' in relative.parts:
        raise ValueError('invalid relative Lineage folder')
    # The instance area and registered Project must exist. Only the agents
    # container and the Lineage itself may be reconstructed.
    root = area / relative.parts[0] if lineage.get('project_id') else area
    parts = folder.relative_to(root).parts
    pending = []
    with ExitStack() as stack:
        stack.enter_context(secure_paths.open_directory(root))
        try:
            parent = stack.enter_context(secure_paths.open_directory(root, parts))
        except FileNotFoundError:
            pending.append(str(folder.relative_to(area)) + '/')
            parent = stack.enter_context(secure_paths.open_directory(root, parts, create=True)) if apply else None

        for name in ('workspace', 'residents', 'runtime', 'LINEAGE.md', 'README.md'):
            directory = name in ('workspace', 'residents', 'runtime')
            try:
                if parent is None:
                    raise FileNotFoundError
                mode = secure_paths.stat_child(parent, name).st_mode
            except FileNotFoundError:
                pending.append(name)
                if not apply:
                    continue
                if name in ('residents', 'runtime'):
                    with secure_paths.open_directory(root, (*parts, name), create=True):
                        pass
                else:
                    # Publish completed content atomically through verified parents.
                    # Existing Workspace contents belong to their users.
                    publish_missing(parent, name, lineage)
            else:
                if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
                    raise ValueError(f'unexpected file type at {name}')
    return pending


def publish_missing(parent, name, lineage):
    from management_portal.society_service.lineage_state import _lineage_readme_text
    from management_portal.workspace_seed import create_workspace_folder

    staging = '.lineage-repair-' + uuid4().hex
    try:
        with secure_paths.private_child(parent, staging, create=True) as stage:
            if name == 'workspace':
                # Seed the standard files in a private staging directory.
                if os.name == 'nt':
                    base = secure_paths.directory_path(stage)
                else:
                    base = Path('/dev/fd') / str(stage)
                create_workspace_folder(base / name, 'Lineage')
            else:
                fd = secure_paths.open_child(stage, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    if name == 'README.md':
                        output.write(_lineage_readme_text(lineage))
            secure_paths.rename_child_no_replace(stage, name, parent, name)
    finally:
        # Leave a nonempty, private staging folder intact after a failed publish.
        with suppress(OSError):
            secure_paths.rmdir_child(parent, staging)


def repair(connection, row, evidence, *, apply):
    from management_common.instance_locations import stored_location
    from management_portal.resources.workspace_store import get_workspace_store
    from management_portal.society_service.identity_contract import creation_candidate_id

    row = dict(row)
    lid, project = row['lineage_id'], row['project_id']
    directory_metadata(json_value(row['directory_json']), lid)
    area = area_path('projects' if project else 'lineages')
    folder = lineage_folder_for_project(lid, project)
    pending = folder_entries(row, area, folder, apply=False)
    workspace = folder / 'workspace'
    table = f'"{_database_schema("workspace")}".workspaces'
    owner = connection.execute(
        f'SELECT owner_id FROM {table} WHERE path=%s AND deleted_at IS NULL',
        (stored_location(workspace),)).fetchone()
    if owner and owner['owner_id'] != lid:
        raise ValueError('Workspace registered with another owner')
    change = replacement(row['description'], evidence)
    result = {}
    if pending:
        result['missing'] = pending
    if not owner:
        result['register_workspace'] = True
    if change is not None:
        result['replace_description'] = True
    elif (row['description'] or '').startswith(OLD_PREFIX):
        result['preserve_description'] = True
    # Publication receipts advance only after both the descriptor and index
    # have been acknowledged. This also recovers older, source-only applies.
    if change is None and len(evidence) == 1:
        title, personal = evidence[0]
        if title and row['description'] == ('' if personal else 'Resident Lineage：' + title):
            receipt = connection.execute(
                'SELECT projection_json FROM lineage_resource_projection WHERE lineage_id=%s',
                (lid,)).fetchone()
            published = json_value(receipt['projection_json']) if receipt else {}
            if int(published.get('revision') or 0) < row['revision']:
                result['publish_description'] = True
    if apply:
        if not owner:
            get_workspace_store().ensure(creation_candidate_id('workspace'), str(workspace),
                                         owner_id=lid, connection=connection)
        if pending:
            folder_entries(row, area, folder, apply=True)
        if change is not None:
            connection.execute('UPDATE lineages SET description=%s, revision=revision+1, '
                               'updated_at=clock_timestamp(),graph_updated_at=clock_timestamp() '
                               'WHERE lineage_id=%s AND description=%s', (change, lid, row['description']))
    return result


def migrate(database, *, apply=False, lineage_ids=()):
    report = {}
    query = ('SELECT lineage_id, project_id, title, description, directory_json, revision '
             'FROM lineages WHERE deleted_at IS NULL')
    params = ()
    if lineage_ids:
        from management_portal.society_service.lineage_storage import LINEAGE_ID_RE
        if any(not LINEAGE_ID_RE.fullmatch(lid) for lid in lineage_ids):
            raise ValueError('Invalid selected Lineage id')
        query += ' AND lineage_id=ANY(%s)'
        params = (list(lineage_ids),)
    with database.readonly_snapshot() as conn:
        evidence = creation_names(conn)
        rows = conn.execute(query + ' ORDER BY lineage_id', params).fetchall()
        missing_ids = set(lineage_ids).difference(row['lineage_id'] for row in rows)
        for lid in missing_ids:
            report[lid] = {'conflict': 'Selected Lineage is missing or deleted'}
        for row in rows:
            lid = row['lineage_id']
            try:
                if apply:
                    from management_common.directory_cleanup_store import get_directory_cleanup_store
                    queue = get_directory_cleanup_store()
                    with database.transaction() as writer:
                        queue.lock(writer)
                        current = writer.execute(query + ' AND lineage_id=%s FOR UPDATE SKIP LOCKED',
                                                 (*params, lid)).fetchone()
                        if current is None:
                            raise ValueError('Lineage busy or no longer active')
                        if writer.execute('SELECT 1 FROM lineage_deletion_operations WHERE lineage_id=%s',
                                          (lid,)).fetchone():
                            raise ValueError('Lineage deletion is in progress')
                        queue.assert_available(lineage_folder_for_project(lid, current['project_id']),
                                               connection=writer)
                        result = repair(writer, current, evidence[lid], apply=True)
                    if result.get('replace_description') or result.get('publish_description'):
                        from management_portal.society_service import lineage_state
                        # The publisher takes the canonical lock file. Verify it
                        # inside the same fenced maintenance window as the repair.
                        folder = lineage_folder_for_project(lid, current['project_id'])
                        try:
                            with secure_paths.open_directory(folder, ('runtime',)) as runtime:
                                try:
                                    info = secure_paths.stat_child(runtime, 'resource-projection.lock')
                                except FileNotFoundError:
                                    pass
                                else:
                                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                                        raise ValueError('Unsafe resource projection lock file')
                            lineage_state._publish_lineage_resource_projection(lid, None)
                        except Exception as exc:
                            result['conflict'] = f'Source committed, resource projection pending: {exc}'
                else:
                    result = repair(conn, row, evidence[lid], apply=False)
            except (ValueError, OSError, RuntimeError) as exc:
                result = {'conflict': str(exc)}
            if result:
                report[lid] = result
    return {'mode': 'apply' if apply else 'check', 'inspected': len(rows), 'lineages': report}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--lineage-id', dest='lineages', action='append', default=[])
    args = parser.parse_args()
    report = migrate(portal_database(schema='lineage'), apply=args.apply, lineage_ids=args.lineages)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(int(any('conflict' in item for item in report['lineages'].values())))
