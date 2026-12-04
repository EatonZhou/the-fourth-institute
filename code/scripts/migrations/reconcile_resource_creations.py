"""Review interrupted ResourceService operations. Apply only to a quiescent instance.

python -m scripts.migrations.reconcile_resource_creations --dry-run --output review.json
python -m scripts.migrations.reconcile_resource_creations --apply --review review.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

import psycopg
from psycopg.rows import dict_row

from management_common.directory import dependencies
from management_common.directory.paths import DirectoryComparison, cleanup_path
from management_common.portal.database import portal_database
from management_portal.resources.config import resource_database_schema
from management_portal.resources.creation import cancel_resource_creation, creation_operation_key
from management_portal.resources.registration import ResourceRegistrationStore
from management_portal.society_service.creation_intents import resident_creation_intent, record_intent_cancellation

MIGRATION = 'plan-183/resource-creation-v1'
FORKS = {'resident_8e3e223194cd', 'resident_6e008bd7cb8e', 'resident_49459a9828cb'}
DIRECTORIES = {'runtime', 'workspace', 'workspace/HDD'}
FILES = {'resident.md', 'workspaces.md', 'workspace/README.md', 'workspace/HDD/INDEX.md'}


def table(domain, name):
    return f'"{portal_database(schema=domain).schema}".{name}'


def present(conn, target):
    return conn.execute('SELECT to_regclass(%s) IS NOT NULL AS ok', (target,)).fetchone()['ok']


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def inventory(root):
    result = {}
    def visit(directory):
        for child in directory.iterdir():
            key = child.relative_to(root).as_posix()
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode) and key in DIRECTORIES and info.st_dev == root.lstat().st_dev:
                result[key] = 'directory'
                visit(child)
            elif (key in FILES and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                  and info.st_size <= 256 * 1024):
                result[key] = hashlib.sha256(child.read_bytes()).hexdigest()
            else:
                raise ValueError('Unexpected material in unfinished Fork: ' + key)
    visit(root)
    return result


def fork_proof(conn, row):
    rid = row['resource_id']
    key = row['operation_id']
    intent_table = table('directory_lifecycle', 'society_creation_intents')
    candidates = conn.execute(f"SELECT * FROM {intent_table} WHERE snapshot->'record'->>'resident_id'=%s",
                              (rid,)).fetchall()
    if len(candidates) != 1:
        raise ValueError('Expected one frozen Fork intent')
    intent = candidates[0]
    snapshot = intent['snapshot']
    record = snapshot['record']
    actor = row['actor']
    request = intent['request']
    # Older Requests omitted the two optional null settings.
    payload = dict(row['payload'])
    for field in ('settings', 'reporting'):
        if field not in payload and request.get(field) is None and field in request:
            payload[field] = None
    if (not intent['operation_id'].startswith('create_resident_context_fork:')
            or key != creation_operation_key(actor, intent['operation_id'])
            or request != payload or intent['scope_id'] != row['scope_id']
            or actor != request.get('actor') or actor != record['created_by']
            or snapshot.get('completed') or snapshot.get('cancellation_requested') or row['completed']
            or request['lineage_source'].split(':') != ['lineage', record['lineage_id'], request['source_resident_id']]):
        raise ValueError('Frozen request, parent, scope or actor changed')
    cancelled = snapshot.get('cancellation', {})
    if row['aborted'] != (cancelled.get('actor') == MIGRATION) or (cancelled and not row['aborted']):
        raise ValueError('Foreign cancellation')
    if len(row['artifacts']) != 1:
        raise ValueError('Unexpected number of Fork artifacts')
    artifact = row['artifacts'][0]
    if (artifact['kind'] != 'directory' or artifact.get('ready') is not True
            or artifact.get('git_dependency') or artifact.get('unproven_stages')
            or (not row['aborted'] and artifact['writer'].get('ended') is not True)):
        raise ValueError('Creation writer or artifact is unresolved')
    root = cleanup_path(artifact['path'])
    stage = cleanup_path(artifact['stage'])
    if (root != Path(record['workspace_path']) / 'residents' / rid
            or root.parent.parent.name != record['lineage_id'] or stage.parent != root.parent
            or not stage.name.startswith('.tfi-create-') or os.path.lexists(stage)
            or any(parent.is_symlink() for parent in root.parents)):
        raise ValueError('Resident and staging locations changed')
    for domain, name, ident, ids in (
        ('society', 'residents', 'resident_id', [rid]),
        ('resource_registry', 'current_resource_documents', 'document_id', [rid, record['owned_workspace_id']]),
        ('resource_registry', 'deleted_identities', 'resource_id', [rid, record['owned_workspace_id']]),
        ('resource_lifecycle', 'allocations', 'resource_id', [rid, record['owned_workspace_id']]),
    ):
        found = conn.execute(f'SELECT 1 FROM {table(domain,name)} WHERE {ident}=ANY(%s) LIMIT 1', (ids,)).fetchone()
        if found:
            raise ValueError('Identity has another owner or deletion history in ' + name)
    claims = conn.execute(f"SELECT operation_id,location,purpose FROM {table('directory_lifecycle','path_reservations')} "
                          'WHERE operation_id=ANY(%s) OR location=ANY(%s)',
                          ([key, artifact['stage_operation']], [artifact['stage'], artifact['path']])).fetchall()
    if {(r['operation_id'], r['location'], r['purpose']) for r in claims} != {
            (key, artifact['path'], 'resource_creation'),
            (artifact['stage_operation'], artifact['stage'], 'resource_creation')}:
        raise ValueError('Unexpected reservation set')
    ready = conn.execute(f"SELECT ready FROM {table('directory_lifecycle','directory_dependency_state')} "
                         "WHERE singleton").fetchone()
    dirty = conn.execute(f"SELECT 1 FROM {table('directory_lifecycle','directory_dependency_dirty')} LIMIT 1").fetchone()
    if not ready or not ready['ready'] or dirty:
        raise ValueError('Directory ownership index is incomplete')
    comparison = DirectoryComparison()
    for location in (root, stage):
        for dep in dependencies.overlaps(conn, location, comparison=comparison):
            if dep['kind'] == 'reservation' and dep['object_id'] in {key, artifact['stage_operation']}:
                continue
            if dep['disposition'] == 'claim' or dep['kind'] == 'cleanup' or comparison.contains(
                    location, cleanup_path(dep['location'])):
                raise ValueError('Conflicting directory owner: ' + dep['object_id'])
    exists = os.path.lexists(root)
    if exists:
        st = root.lstat()
        if not stat.S_ISDIR(st.st_mode) or [st.st_dev, st.st_ino] != artifact['identity']:
            raise ValueError('Creation inode was replaced')
    elif not row['aborted']:
        raise ValueError('Original directory missing')
    return dict(resource_id=rid, operation_id=key, intent=intent['operation_id'], actor=actor,
                lineage_id=record['lineage_id'], scope=row['scope_id'], location=artifact['path'],
                identity=artifact['identity'], stage=artifact['stage'], stage_operation=artifact['stage_operation'],
                request_sha256=digest(request), record_sha256=digest(record),
                workspace_dependencies=row['workspace_dependencies'], files=inventory(root) if exists else None)


def registrations(conn):
    ledger = table(resource_database_schema(), 'resource_registration_operations')
    if not present(conn, ledger):
        return []
    rows = conn.execute(f'SELECT operation_id,resource_id,resource_type,scope_id,fingerprint,actor,created_at '
                        f'FROM {ledger} WHERE NOT completed AND NOT deleted ORDER BY operation_id').fetchall()
    result = []
    for row in rows:
        row = dict(row)
        rid = row['resource_id']
        timestamp = row.pop('created_at')
        receipts = table('resource_instructions', 'instruction_executions')
        receipt = None
        if present(conn, receipts):
            candidates = conn.execute(f'SELECT instruction_id,request_key,status,error_json FROM {receipts} '
                "WHERE caller=%s AND instruction='RegisterResource' AND created_at BETWEEN "
                "%s::timestamptz-interval '1 hour' AND %s::timestamptz+interval '1 hour'",
                (row['actor'], timestamp, timestamp)).fetchall()
            for candidate in candidates:
                for op in ('RegisterResource:' + (candidate['request_key'] or ''), candidate['instruction_id']):
                    if creation_operation_key(row['actor'], op).split(':')[1] == row['operation_id']:
                        error = candidate['error_json'] or {}
                        receipt = dict(instruction_id=candidate['instruction_id'], status=candidate['status'],
                                       commit_state=error.get('commit_state'), code=error.get('code'))
        evidence = []
        for domain, name, field in (
            ('resource_registry','current_resource_documents','document_id'),
            ('resource_registry','deleted_identities','resource_id'),
            ('resource_lifecycle','allocations','resource_id'),
            ('directory_lifecycle','resource_creations','resource_id'),
            *([('workbenches','apps','id')] if row['resource_type'] == 'workbench' else []),
        ):
            target = table(domain, name)
            if not present(conn, target):
                evidence.append('missing table ' + name)
            elif conn.execute(f'SELECT 1 FROM {target} WHERE {field}=%s LIMIT 1', (rid,)).fetchone():
                evidence.append(domain + '.' + name)
        result.append(dict(**row, created_at=timestamp.isoformat(), owner_evidence=evidence, receipt=receipt))
    return result


def review():
    db = portal_database(schema='directory_lifecycle')
    forks, blocked, additional = [], {}, []
    with psycopg.connect(db.dsn, options='-c default_transaction_read_only=on', row_factory=dict_row) as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        conn.execute("SET LOCAL timezone='UTC'")
        creations = table('directory_lifecycle','resource_creations')
        if present(conn, creations):
            for row in conn.execute(f'SELECT * FROM {creations} WHERE NOT completed AND NOT cleanup_complete '
                                    'ORDER BY resource_id').fetchall():
                rid = row['resource_id']
                if rid not in FORKS:
                    additional.append(rid)
                    continue
                try:
                    forks.append(fork_proof(conn, row))
                except (ValueError, KeyError, OSError) as exc:
                    blocked[rid] = str(exc)
        return dict(migration=MIGRATION, database=conn.execute('SELECT current_database() AS db').fetchone()['db'],
                    schema=db.schema, forks=forks, blocked=blocked, other_creations=additional,
                    registrations=registrations(conn))


def match_review(found, expected, aborted):
    if found.get('files') is None and aborted:
        expected = {**expected, 'files': None}
    if found != expected:
        raise ValueError('Fork ownership or contents changed since review: ' + expected['resource_id'])


def apply(reviewed):
    now = review()
    for field in ('migration', 'database', 'schema'):
        if now[field] != reviewed[field]:
            raise ValueError('Review belongs to another target')
    if reviewed['blocked'] or now['blocked']:
        raise ValueError('Unresolved Fork ownership: ' + str(now['blocked'] or reviewed['blocked']))
    from management_portal.permission_system.access import identity_store
    from management_portal.permission_system.engine.store import Store
    identity_store.install()
    Store().install()
    ResourceRegistrationStore().install()
    results = []
    for expected in reviewed['forks']:
        rid = expected['resource_id']
        if rid not in FORKS:
            raise ValueError('Fork outside reviewed incident')
        with resident_creation_intent(rid) as intent:
            def validate(row, conn):
                match_review(fork_proof(conn, row), expected, row['aborted'])
            from management_portal.resources.creation import get_resource_creation
            current = get_resource_creation(rid)
            if current['cleanup_complete']:
                if (not current['aborted'] or current['completed'] or current['operation_id'] != expected['operation_id']
                        or intent.snapshot.get('cancellation', {}).get('actor') != MIGRATION):
                    raise ValueError('Another operation completed this creation')
                results.append(dict(resource_id=rid, cleanup_complete=True, already_applied=True))
                continue
            result = cancel_resource_creation(rid, validate=validate,
                        record_cancellation=lambda row, conn: record_intent_cancellation(intent, MIGRATION, conn))
            if not result['cleanup_complete'] or result['errors']:
                raise RuntimeError(str(result))
            results.append(result)
    live = {item['operation_id']:item for item in now['registrations']}
    annotated = []
    db = ResourceRegistrationStore()._database
    for item in reviewed['registrations']:
        receipt = item['receipt']
        if not receipt or receipt['status'] != 'failed' or item['owner_evidence']:
            continue
        if item != live.get(item['operation_id']):
            raise ValueError('Registration changed since review: ' + item['resource_id'])
        # The receipt proves that the request failed. Preserve the allocation, scope,
        # fingerprint and domain outcome, including explicitly unknown commit states.
        error = 'RegisterResource/' + receipt['instruction_id'] + '/' + str(receipt['commit_state'])
        with db.transaction() as conn:
            row = conn.execute('UPDATE resource_registration_operations SET last_registration_error=%s '
                'WHERE operation_id=%s AND resource_id=%s AND actor=%s AND scope_id=%s AND fingerprint=%s '
                'AND NOT completed AND NOT deleted AND (last_registration_error IS NULL OR last_registration_error=%s) '
                'RETURNING resource_id', (error, item['operation_id'], item['resource_id'], item['actor'],
                                          item['scope_id'], item['fingerprint'], error)).fetchone()
            if row is None:
                raise ValueError('Registration received a newer result: ' + item['resource_id'])
            annotated.append(item['resource_id'])
    return dict(forks=results, registration_failure_receipts=annotated,
                new_registrations=sorted(set(live)-{item['operation_id'] for item in reviewed['registrations']}),
                other_creations=now['other_creations'])


def verify(reviewed):
    """Independent read-back of owner cancellation, filesystem and replay fences."""
    db = portal_database(schema='directory_lifecycle')
    live = review()
    if any(reviewed[field] != live[field] for field in ('migration', 'database', 'schema')):
        raise ValueError('Review belongs to another target')
    verified = []
    version_triggers = []
    with psycopg.connect(db.dsn, options='-c default_transaction_read_only=on', row_factory=dict_row) as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        for domain, relation, trigger in (
            ('portal_identity', 'user_accounts', 'account_revision_changed'),
            ('permission', 'scheme_nodes', 'path_version_changed'),
            ('permission', 'active_scheme', 'path_selection_changed'),
            ('permission', 'schemes', 'path_scheme_changed'),
        ):
            row = conn.execute("SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s) AND tgname=%s "
                               "AND tgenabled IN ('O','A')", (table(domain,relation), trigger)).fetchone()
            if not row:
                raise ValueError('Committed-version trigger missing: ' + trigger)
            version_triggers.append(trigger)
        column = conn.execute("SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attname=%s "
                              "AND NOT attisdropped", (table(resource_database_schema(),'resource_registration_operations'),
                                                       'last_registration_error')).fetchone()
        if not column:
            raise ValueError('Registration outcome column missing')
        for fork in reviewed['forks']:
            row = conn.execute(f"SELECT completed,aborted,cleanup_complete FROM {table('directory_lifecycle','resource_creations')} "
                               "WHERE resource_id=%s AND operation_id=%s", (fork['resource_id'],fork['operation_id'])).fetchone()
            intent = conn.execute(f"SELECT snapshot FROM {table('directory_lifecycle','society_creation_intents')} "
                                  "WHERE operation_id=%s", (fork['intent'],)).fetchone()
            claims = conn.execute(f"SELECT 1 FROM {table('directory_lifecycle','path_reservations')} "
                                  "WHERE operation_id=ANY(%s)", ([fork['operation_id'],fork['stage_operation']],)).fetchall()
            if (not row or row['completed'] or not row['aborted'] or not row['cleanup_complete'] or claims
                    or not intent or intent['snapshot'].get('cancellation', {}).get('actor') != MIGRATION
                    or any(os.path.lexists(cleanup_path(fork[field])) for field in ('location','stage'))):
                raise ValueError('Cleanup not verified: ' + fork['resource_id'])
            verified.append(fork['resource_id'])
        for item in reviewed['registrations']:
            row = conn.execute(f"SELECT * FROM {table(resource_database_schema(),'resource_registration_operations')} "
                               "WHERE operation_id=%s", (item['operation_id'],)).fetchone()
            if not row or row['completed'] or row['deleted'] or any(
                    row[k] != item[k] for k in ('actor','scope_id','resource_id','resource_type','fingerprint')):
                raise ValueError('Registration replay fence changed: ' + item['resource_id'])
            receipt = item['receipt']
            if receipt and receipt['status'] == 'failed' and not item['owner_evidence']:
                expected = 'RegisterResource/' + receipt['instruction_id'] + '/' + str(receipt['commit_state'])
                if row.get('last_registration_error') != expected:
                    raise ValueError('Registration failure receipt missing: ' + item['resource_id'])
    return dict(verified_forks=verified, version_triggers=version_triggers, verified_registration_fences=len(reviewed['registrations']),
                new_registrations=sorted({r['resource_id'] for r in live['registrations']}
                                         - {r['resource_id'] for r in reviewed['registrations']}),
                other_creations=live['other_creations'], blocked=live['blocked'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--verify', action='store_true')
    mode.add_argument('--dry-run', action='store_true')
    parser.add_argument('--review', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if (args.apply or args.verify) and not args.review:
        parser.error('--apply and --verify require the previously reviewed manifest')
    if args.output and args.review and args.output.resolve() == args.review.resolve():
        parser.error('use a separate output for the apply receipt')
    if args.dry_run:
        result = review()
    else:
        reviewed = json.loads(args.review.read_text())
        result = apply(reviewed) if args.apply else verify(reviewed)
    output = json.dumps(result, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        args.output.write_text(output)
    else:
        print(output, end='')


if __name__ == '__main__':
    main()
