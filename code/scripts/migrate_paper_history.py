"""Migrate Paper history during a write pause. Run from code with PYTHONPATH=."""
import argparse
import json
import re
import stat
from pathlib import Path

from management_common.clock import utc_now_iso
from management_common.location_records import located_record
from management_common.portal.database import _database_schema, portal_database
from management_common.principal.principal_core import actor_principal
from management_common.state import deletions
from management_common.tasks import store
from management_common.tasks.schema import task_table
from management_portal.features.paper import summary_input
from management_portal.identity import presentation_store
from management_portal.resources.config import resource_database_schema
from management_portal.workbench import personal_bindings, tables


def require(condition, message):
    if not condition:
        raise ValueError(message)


def migrate_conversations(conn, app_id, expected_revision, expected_count):
    """Copy the exact published scopes before publishing a revision without them."""
    row = conn.execute("SELECT * FROM apps WHERE id=%s AND native_entrypoint='paper' FOR UPDATE",
                       (app_id,)).fetchone()
    require(row and row['revision'] == row['published'], 'Paper missing or has an unpublished draft')
    old = tables.manifest(conn, row, expected_revision)
    sources = personal_bindings.declarations(old['bindings'])
    require(len(sources) == expected_count, 'Published personal scope count changed')
    current = tables.manifest(conn, row)
    shared = personal_bindings.shared_bindings(old['bindings'])
    replay = row['revision'] == expected_revision + 1
    require(row['revision'] == expected_revision or
            (replay and current['bindings'] == shared), 'Paper revision or bindings changed')
    ui = _database_schema('portal_ui')
    society = _database_schema('society')
    conn.execute(f'SET LOCAL search_path TO "{ui}"')
    for scope, source in sources.items():
        owner, key = personal_bindings.personal_scope(scope).groups()
        require(actor_principal(owner).kind == 'user', 'Personal scope has no User owner')
        rid = source['resident_id']
        resident = conn.execute(f'''SELECT created_by,owned_workspace_id FROM "{society}".residents
            WHERE resident_id=%s FOR SHARE''', (rid,)).fetchone()
        require(resident and resident['created_by'] == owner and resident['owned_workspace_id'],
                f'Cannot verify conversation owner and owned Workspace for {rid}')
        value = {'workspace_key': key, 'resident_id': rid, 'workspace_id': resident['owned_workspace_id']}
        existing = presentation_store.association_value(conn, owner, 'paper.conversations', scope)
        if existing is not None:
            require(all(existing.get(k) == v for k, v in value.items()), 'Conflicting Paper association')
        invocation = presentation_store.association_value(conn, owner, 'resident-invocations', scope)
        require(invocation is None or invocation.get('resident_id') == rid, 'Conflicting invocation reference')
        if replay:
            require(existing is not None and invocation is None, 'Incomplete conversation migration')
        else:
            presentation_store.write_association(conn, owner, 'paper.conversations', scope, value)
            presentation_store.remove_association(conn, owner, 'resident-invocations', scope)
            require(presentation_store.association_value(conn, owner, 'paper.conversations', scope) == value,
                    'Conversation reference verification failed')
    conn.execute(f'SET LOCAL search_path TO "{_database_schema("workbenches")}"')
    if sources and not replay:
        revision = expected_revision + 1
        updated = utc_now_iso()
        conn.execute("UPDATE apps SET revision=%s,published=%s,updated_at=%s WHERE id=%s",
                     (revision, revision, updated, app_id))
        tables.save_version(conn, app_id, revision, {**current, 'bindings': shared, 'updated_at': updated})
        require(tables.manifest(conn, row, revision)['bindings'] == shared, 'Binding migration failed')
    return len(sources) if not replay else 0


def migrate_jobs(conn):
    tasks = task_table()
    missing = conn.execute(f"""SELECT count(*) FROM {tasks} WHERE kind='paper-summary'
        AND payload#>'{{run_data,summary_input}}' IS NULL
        AND (ended_at IS NULL OR state NOT IN ('succeeded','failed','cancelled'))""").fetchone()[0]
    require(not missing, 'Unfinished summary without a verified input locator')
    old_marker = 'tfi.paper-summary-input.v1'
    marked = conn.execute(f"""SELECT task_id,payload FROM {tasks} WHERE kind='paper-summary'
        AND payload#>>'{{run_data,summary_input,schema}}'=%s FOR UPDATE""", (old_marker,)).fetchall()
    for row in marked:
        data = row['payload']['run_data']
        data['summary_input']['schema'] = summary_input.SCHEMA
        store.record(conn, 'paper-summary', row['task_id'], merge={'payload': {'run_data': data}}, touch=False)
    require(not conn.execute(f"""SELECT 1 FROM {tasks} WHERE kind='paper-summary'
        AND payload#>>'{{run_data,summary_input,schema}}'=%s LIMIT 1""", (old_marker,)).fetchone(),
            'Old summary marker remains')

    reviews = conn.execute(f"""SELECT task_id,subject,actor,result_ref,updated_at,payload,state,ended_at
        FROM {tasks} WHERE kind='paper-review' AND result_ref ? 'removed' FOR UPDATE""").fetchall()
    removed = 0
    for row in reviews:
        flag = row['result_ref']['removed']
        require(isinstance(flag, bool), 'Unexpected review deletion flag')
        if flag:
            require(row['ended_at'] and row['state'] in ('failed','cancelled','succeeded'),
                    'Deleted review is still active')
            rid = row['task_id']
            deletions.record(conn, 'paper-review-job', rid, parent_id=row['subject'], owner_id=row['actor'],
                             title=row['payload'].get('title') or '', deleted_at=row['updated_at'],
                             deleted_by='', cause='paper-review-job-delete')
            require(deletions.get(conn, 'paper-review-job', rid)['parent_id'] == row['subject'],
                    'Deletion identity conflict')
            removed += 1
        store.record(conn, 'paper-review', row['task_id'], remove={'result_ref': [('removed',)]}, touch=False)
    require(not conn.execute(f"""SELECT 1 FROM {tasks} WHERE kind='paper-review'
        AND result_ref ? 'removed' LIMIT 1""").fetchone(), 'A review deletion flag remains')

    # A missing stage receipt cannot prove a delivery was rejected.
    paper = _database_schema('paper')
    for table, kind, envelope in [('deep_read_jobs','deep-read','resident_handoff'),
                                  ('exp_jobs','exp',"usage->'_job_execution'")]:
        active = conn.execute(f"""SELECT 1 FROM "{paper}".{table} p JOIN {tasks} t ON t.task_id=p.job_id
            AND t.kind=%s WHERE t.ended_at IS NULL AND ({envelope})->>'legacy_unconfirmed'='true' LIMIT 1""",
                              ('paper-' + kind,)).fetchone()
        require(not active, 'Unresolved stage delivery in ' + table)
    require(not conn.execute(f"""SELECT 1 FROM {tasks} WHERE kind='paper-review' AND ended_at IS NULL
        AND payload#>>'{{handoff,_job_execution,legacy_unconfirmed}}'='true' LIMIT 1""").fetchone(),
            'Unresolved review delivery')
    figure_tasks = conn.execute(f"""SELECT task_id,payload FROM {tasks}
        WHERE kind='paper-figure' AND ended_at IS NULL""").fetchall()
    for task in figure_tasks:
        from management_portal.features.paper.figures import _figures_json_path
        from management_portal.features.paper.store import _paper_by_id
        payload = task['payload']
        path = _figures_json_path(_paper_by_id(payload['paper_id']) or {})
        require(path and path.is_file(), 'Missing active figure record: ' + task['task_id'])
        figures = json.loads(path.read_text(encoding='utf-8'))
        entry = next((f for f in figures if f['figure_id'] == payload['figure_id']), None)
        if entry and payload.get('generated_id'):
            entry = next((g for g in entry.get('generated', []) if g['generated_id'] == payload['generated_id']), None)
        require(entry is not None and not (entry.get('_job_execution') or {}).get('legacy_unconfirmed'),
                'Unresolved figure delivery: ' + task['task_id'])
    return {'summary_markers': len(marked), 'review_deletions': removed}


def migrate_keywords(conn):
    from management_portal.features.paper.resource_index import PaperManifestAdapter
    from management_portal.features.paper import store as papers

    schema = _database_schema(resource_database_schema())
    index = f'"{schema}".resource_index_records'
    column = conn.execute("""SELECT data_type FROM information_schema.columns
        WHERE table_schema=%s AND table_name='resource_index_records' AND column_name='record_json'""",
                          (schema,)).fetchone()
    require(column and column[0] == 'jsonb', 'Paper resource index must already use jsonb')
    pending = f"record_json->>'resource_type'='paper' AND record_json->>'_paper_keyword_text' IS NULL"
    rows = conn.execute(f'SELECT resource_id,record_json FROM {index} WHERE {pending} FOR UPDATE').fetchall()
    for row in rows:
        record = located_record(row['record_json'])
        path = Path(record['source']['path']).resolve()
        require(path.name == 'manifest.json' and path.is_relative_to(papers.PAPER_STORE.items_root.resolve()),
                'Unexpected Paper manifest location')
        paper = papers.PAPER_STORE.manifest_to_paper(papers.PAPER_STORE.read_manifest(path), path)
        require(paper['id'] == row['resource_id'], 'Paper manifest identity mismatch')
        keyword = PaperManifestAdapter()._record_for_paper(papers._paper_public(paper))['_paper_keyword_text']
        conn.execute(f"""UPDATE {index} SET record_json=jsonb_set(record_json,'{{_paper_keyword_text}}',
            to_jsonb(%s::text)) WHERE resource_id=%s""", (keyword, row['resource_id']))
    require(not conn.execute(f'SELECT 1 FROM {index} WHERE {pending} LIMIT 1').fetchone(),
            'Unprojected Paper keyword row remains')
    return len(rows)


def retire_unused_locks(*, apply):
    """After stopping old writers, unlink only their empty named lock files."""
    from management_common.portal.paths import path
    roots = ((path("papers"), "_work/run_locks"), (path("runtime"), "locks/ui-association"))
    candidates = []
    for root, relative in roots:
        directory = root.resolve() / relative
        require(directory.resolve() == directory, 'Unexpected linked lock directory')
        if directory.exists():
            for file in directory.iterdir():
                info = file.lstat()
                require(re.fullmatch(r"[0-9a-f]{64}\.lock", file.name)
                        and stat.S_ISREG(info.st_mode) and not info.st_size, 'Unexpected lock file: ' + str(file))
                candidates.append(file)
    if apply:
        for file in candidates:
            file.unlink(missing_ok=True)
        require(all(not file.exists() for file in candidates), 'Old lock file remains')
    return len(candidates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workbench', required=True)
    parser.add_argument('--source-revision', type=int, required=True)
    parser.add_argument('--source-count', type=int, required=True)
    parser.add_argument('--apply', action='store_true', help='commit the transaction')
    parser.add_argument('--retire-locks', action='store_true',
                        help='also retire old empty lock files after database migration and old-writer shutdown')
    args = parser.parse_args()
    if args.retire_locks:
        retire_unused_locks(apply=False)
    class Preview(Exception):
        pass
    try:
        with portal_database(schema='workbenches').transaction() as conn:
            result = migrate_jobs(conn)
            result['keywords'] = migrate_keywords(conn)
            result['conversations'] = migrate_conversations(conn, args.workbench, args.source_revision, args.source_count)
            if not args.apply:
                raise Preview()
    except Preview:
        pass
    if args.retire_locks:
        result['lock_files'] = retire_unused_locks(apply=args.apply)
    print({'committed': args.apply, **result})


if __name__ == '__main__':
    main()
