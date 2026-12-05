"""Review and enroll legacy Resource/Fork journals in their owners' deadline processing.

Run as a module. Preview and verify use a read-only snapshot. Apply checks the
target and old facts again under row locks, then enqueues only reviewed IDs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from management_common.portal.database import portal_database
from management_portal.resources.config import resource_database_schema
from management_portal.resources.lifecycle_tasks import (
    CREATION, REGISTRATION, enqueue_deadline, registration_evidence,
)
from management_portal.society_service.creation_intents import FORK_KINDS, FORK_TASK, LINEAGE_TASK

VERSION = 'resource-lifecycle-tasks.v1'


def _table(schema, name):
    return f'"{portal_database(schema=schema).schema}".{name}'


def _sources():
    return {
        REGISTRATION: _table(resource_database_schema(), 'resource_registration_operations'),
        CREATION: _table('directory_lifecycle', 'resource_creations'),
        LINEAGE_TASK: _table('directory_lifecycle', 'society_creation_intents'),
        FORK_TASK: _table('directory_lifecycle', 'society_creation_intents'),
    }


def _where(kind):
    if kind in (FORK_TASK, LINEAGE_TASK):
        scope = "scope_id='' AND " if kind == LINEAGE_TASK else ""
        return (scope + "split_part(operation_id, ':', 1)=ANY(%s) AND NOT "
                "coalesce((snapshot->>'completed')::boolean,false) AND NOT snapshot ? 'cancellation' AND NOT snapshot ? 'expiry_review'",
                [sorted(FORK_KINDS) if kind == FORK_TASK else ['lineage']])
    if kind == REGISTRATION:
        return ("NOT completed AND NOT deleted AND NOT coalesce((to_jsonb(r)->>'failed')::boolean,false) "
                "AND NOT coalesce((to_jsonb(r)->>'review_required')::boolean,false)", [])
    return ("NOT completed AND NOT cleanup_complete AND scope_id='' AND to_jsonb(r)->>'expiry_review' IS NULL", [])


def _facts(conn, kind, row):
    proof = dict(row)
    created = proof.pop('created_at', None)
    data = json.dumps(proof, sort_keys=True, ensure_ascii=False).encode()
    if kind in (FORK_TASK, LINEAGE_TASK):
        rid = row['snapshot'].get('lineage_id' if kind == LINEAGE_TASK else 'resident_id')
    else:
        rid = row['resource_id']
    item = dict(kind=kind, operation_id=row['operation_id'], resource_id=rid,
                created_at=created.astimezone(timezone.utc).isoformat() if created else None,
                fingerprint=hashlib.sha256(data).hexdigest())
    blockers = []
    if kind == REGISTRATION:
        blockers = registration_evidence(conn, row)
    elif kind == CREATION:
        if rid.startswith(('resident_', 'lineage_')):
            blockers = ['Society identity requires frozen owner request']
        elif not row['artifacts'] or not row['artifacts'][0].get('writer'):
            blockers = ['no original writer receipt']
    elif not rid:
        blockers = ['no frozen identity']
    else:
        # Bind the review to both journals, including the latest writer and
        # its inode claims. No file contents or request parameters enter a manifest.
        from management_portal.resources.creation import creation_operation_key
        directory = _sources()[CREATION]
        creation = conn.execute(f'SELECT * FROM {directory} WHERE resource_id=%s', (rid,)).fetchone()
        if creation:
            facts = dict(creation)
            actor = facts['actor'] if kind == LINEAGE_TASK else (row['snapshot'].get('record') or {}).get('created_by')
            if (not actor or facts['operation_id'] != creation_operation_key(actor, row['operation_id'])
                    or facts['scope_id'] != row['scope_id'] or facts['payload'] != row['request']
                    or facts['actor'] != actor or facts['completed']):
                blockers.append('unmatched Fork creation journal')
            if not facts['artifacts'] or not facts['artifacts'][0].get('writer'):
                blockers.append('no original writer receipt')
            item['creation_operation_id'] = facts['operation_id']
            item['creation_fingerprint'] = hashlib.sha256(json.dumps(
                facts, sort_keys=True, default=str).encode()).hexdigest()

    item['blocked'] = blockers
    return item


def _target(conn):
    if not conn.execute("SELECT to_regclass(%s)", (_sources()[REGISTRATION],)).fetchone()[0]:
        raise ValueError("Legacy enrollment requires the pre-cutover registration ledger")
    return {'version': VERSION, 'database': conn.execute('SELECT current_database()').fetchone()[0],
            'tables': _sources()}


def _job(conn, item):
    table = _table('business_tasks', 'tasks')
    if not conn.execute('SELECT to_regclass(%s)', (table,)).fetchone()[0]:
        return None
    row = conn.execute(f'SELECT state FROM {table} WHERE kind=%s AND task_id=%s',
                       (item['kind'], item['operation_id'])).fetchone()
    return row[0] if row else None


def preview():
    db = portal_database(schema='directory_lifecycle')
    items = []
    with db.readonly_snapshot() as conn:
        target = _target(conn)
        for kind, table in target['tables'].items():
            if kind in (FORK_TASK, LINEAGE_TASK) and not conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]:
                continue  # Already cut over or never installed.
            where, params = _where(kind)
            for row in conn.execute(f'SELECT * FROM {table} r WHERE {where} ORDER BY operation_id', params):
                item = _facts(conn, kind, row)
                if _job(conn, item) is None:
                    items.append(item)
    paired = {item['creation_operation_id'] for item in items if 'creation_operation_id' in item}
    return dict(target=target, items=[item for item in items
                                      if item['kind'] != CREATION or item['operation_id'] not in paired])


def _review_target(conn, review):
    if review['target'] != _target(conn):
        raise ValueError('Lifecycle review belongs to a different target')


def apply(review):
    db = portal_database(schema='directory_lifecycle')
    results = []
    with db.transaction() as conn:
        _review_target(conn, review)
        for item in review['items']:
            kind, key = item['kind'], item['operation_id']
            table = _sources()[kind]
            if item['blocked']:
                state = 'held'
            elif _job(conn, item) is not None:
                state = 'already_enrolled'
            else:
                where, params = _where(kind)
                row = conn.execute(f'SELECT * FROM {table} r WHERE {where} AND operation_id=%s FOR UPDATE',
                                   [*params, key]).fetchone()
                if row is None or _facts(conn, kind, row) != item:
                    raise ValueError('Reviewed ownership changed: ' + key)
                # A pre-upgrade schema cannot assert the historical age. Repreview
                # after DDL and use the one-day observation grace for those rows.
                if not item['created_at']:
                    raise ValueError('Install owner schemas, then preview again')
                enqueue_deadline(conn, kind, key, datetime.fromisoformat(item['created_at']))
                state = 'enrolled'
            results.append({'operation_id': key, 'state': state})
    return results


def verify(review):
    db = portal_database(schema='directory_lifecycle')
    results = []
    with db.readonly_snapshot() as conn:
        _review_target(conn, review)
        for item in review['items']:
            kind, key = item['kind'], item['operation_id']
            table = _sources()[kind]
            if kind in (FORK_TASK, LINEAGE_TASK) and not conn.execute(
                    'SELECT to_regclass(%s)', (table,)).fetchone()[0]:
                from management_portal.society_service.creation_intents import read_intent
                row = read_intent(conn,key)
            else:
                row = conn.execute(f'SELECT * FROM {table} WHERE operation_id=%s', (key,)).fetchone()
            job = _job(conn, item)
            outcome = 'pending'
            if row is None:
                outcome = 'missing'
            elif kind in (FORK_TASK, LINEAGE_TASK):
                snapshot = row['snapshot']
                if snapshot.get('completed'):
                    outcome = 'completed'
                elif snapshot.get('expiry_review'):
                    outcome = 'review_required'
                elif snapshot.get('cancellation'):
                    pending = conn.execute('SELECT 1 FROM resource_creations WHERE resource_id=%s AND '
                                           'NOT cleanup_complete', (item['resource_id'],)).fetchone()
                    outcome = 'cleanup_pending' if pending else 'cancelled'
            else:
                fields = dict(row)
                for field in ('expiry_review', 'review_required', 'deleted', 'completed', 'failed', 'cleanup_complete'):
                    if fields.get(field):
                        outcome = 'review_required' if field == 'expiry_review' else field
                        break
            done = outcome not in {'missing', 'pending', 'cleanup_pending'}
            results.append(dict(operation_id=key, task=job, outcome=outcome, domain_terminal=done,
                                held=item['blocked']))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--apply', type=Path, metavar='REVIEW')
    mode.add_argument('--verify', type=Path, metavar='REVIEW')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    source = args.apply or args.verify
    if source and args.output and args.output.resolve() == source.resolve():
        parser.error('Use a separate output for the receipt')
    review = json.loads(source.read_text()) if source else None
    result = apply(review) if args.apply else verify(review) if args.verify else preview()
    body = json.dumps(result, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        args.output.write_text(body)
    else:
        print(body, end='')


if __name__ == '__main__':
    main()
