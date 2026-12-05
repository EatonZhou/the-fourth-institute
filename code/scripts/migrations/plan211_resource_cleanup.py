"""Retire reviewed Resource-owned derivatives of a recorded object deletion."""
import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from management_common.knowledge.resource_types import KNOWLEDGE_TYPES
from management_common.database.time import instant, iso_time
from management_common.portal.database import portal_database_url
from management_common.postgres.database import PostgresConnection
from management_common.state.registry import physical_name
from management_portal.resources.creation import retire_deleted_creation
from management_portal.resources.deleted_identity_boundary import resource_kind
from management_portal.resources.registry_store import get_registry_store

DELETED = 'resource_registry.deleted_identities'
CREATED = 'directory_lifecycle.resource_creations'
AUTHORIZED = 'permission.user_authorizations'
DESCRIPTORS = 'resource_registry.discovery_descriptors'
SOURCES = 'resource_registry.domain_live_records'
TASKS = 'business_tasks.tasks'
DERIVATIVES = (CREATED, AUTHORIZED, DESCRIPTORS, SOURCES)
LIVE_OWNERS = {'resident': ('society.residents', 'resident_id'),
               'lineage': ('society.lineages', 'lineage_id'),
               'family': ('society.families', 'resource_id'),
               'workspace': ('workspace.workspaces', 'workspace_id')}
RELATIONS = (DELETED, *DERIVATIVES, TASKS, 'resource_registry.registry_collections',
             'resource_registry.project_registration_records', 'resource_registry.content_directory_records',
             *(rel for rel, _ in LIVE_OWNERS.values()))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def target(conn, database):
    row = conn.execute("""SELECT current_database() AS database, current_user AS role,
        (SELECT oid FROM pg_database WHERE datname=current_database()) AS database_oid,
        system_identifier FROM pg_control_system()""").fetchone()
    if not database or database != row['database']:
        raise ValueError("Wrong target database")
    names = [physical_name(t) for t in RELATIONS]
    ids = conn.execute("SELECT n,n::regclass::oid AS oid FROM unnest(%s::text[]) n ORDER BY n",
                       (names,)).fetchall()
    return {**dict(row), 'relations': {i['n']: i['oid'] for i in ids}}


def current_owners(conn):
    owners = {(kind, row['id']) for kind, (rel, key) in LIVE_OWNERS.items()
              for row in conn.execute(f'SELECT {key} AS id FROM {physical_name(rel)}')}
    relation = physical_name('resource_registry.project_registration_records')
    for row in conn.execute(f"""SELECT item->>'id' AS id FROM {relation},
            jsonb_array_elements(document_json->'projects') item
            WHERE collection='project_registry' AND document_id='projects'"""):
        owners.add(('project', row['id']))
    relation = physical_name('resource_registry.content_directory_records')
    owners.update((resource_kind(r['document_id']), r['document_id']) for r in
                  conn.execute(f"SELECT collection,document_id FROM {relation}"))
    return owners


def inspect(conn):
    deleted = physical_name(DELETED)
    tasks = physical_name(TASKS)
    owners = current_owners(conn)
    items = []
    for table in DERIVATIVES:
        rel = physical_name(table)
        key = {CREATED: 'resource_id', AUTHORIZED: 'resident_id'}.get(table, 'document_id')
        extra = {CREATED: 'AND r.completed AND NOT r.aborted',
                 AUTHORIZED: "AND d.kind='resident'",
                 DESCRIPTORS: 'AND r.collection=d.kind',
                 SOURCES: "AND d.kind IN ('resident','lineage','family')"}[table]
        query = f"""SELECT d.kind,d.resource_id,d.cause,d.xmin::text AS marker_version,
                r.xmin::text AS version, to_jsonb(r) AS body
                FROM {deleted} d JOIN {rel} r ON r.{key}=d.resource_id {extra}"""
        for row in conn.execute(query):
            kind, rid, cause, body = (row[k] for k in ('kind','resource_id','cause','body'))
            if not cause or not rid or resource_kind(rid) != kind or (kind, rid) in owners:
                raise ValueError(f"Conflicting deletion or current owner for {kind}/{rid}")
            item = {'table': table, 'kind': kind, 'id': rid, 'cause': cause,
                    'marker_version': row['marker_version'], 'version': row['version'],
                    'row_digest': digest(body)}
            if table == CREATED:
                if kind not in (*LIVE_OWNERS, 'project', 'paper', 'knowledge', *KNOWLEDGE_TYPES):
                    raise ValueError(f"Creation needs a domain owner check for {kind}/{rid}")
                if (not body['actor'].strip() or not re.fullmatch(r'resource-create:[0-9a-f]{64}', body['operation_id'])
                        or body['expiry_review']
                        or any(a.get('unproven_stages') for a in body['artifacts'])):
                    raise ValueError(f"Unresolved creation for {kind}/{rid}")
                job = conn.execute(f"""SELECT xmin::text AS version,owner_service,subject,actor,state,
                        cancel_requested_at,payload,result_ref FROM {tasks}
                        WHERE kind='resource-creation' AND task_id=%s""", (body['operation_id'],)).fetchone()
                if job and (job['actor'] != body['actor'] or job['subject'] != rid or
                            job['owner_service'] != 'ResourceService' or job['cancel_requested_at']
                            or job['payload'] or job['state'] not in ('queued','running','succeeded')
                            or job['result_ref'].get('retired') or 'creation' in job['result_ref']):
                    raise ValueError(f"Conflicting creation operation for {rid}")
                item.update(operation=body['operation_id'], actor=body['actor'],
                            task_version=job['version'] if job else None)
                if kind == 'project':
                    item['receipt_digest'] = digest({**body, 'created_at': iso_time(instant(body['created_at']))})
            elif table == AUTHORIZED:
                if not all(body[k] for k in ('message_id','a_node','r_node','credential_id','authorization_id')):
                    raise ValueError(f"Invalid authorization for {rid}")
            elif body['document_json'].get('resource_id') != rid or body['revision'] <= 0:
                raise ValueError(f"Invalid registry record for {rid}")
            items.append(item)
    return sorted(items, key=lambda item: (item['table'], item['kind'], item['id'], item['row_digest']))


def verify_receipts(conn, items):
    tasks = physical_name(TASKS)
    markers = {(r['kind'], r['id'], r['cause'], r['marker_version']) for r in items}
    if markers:
        kinds, ids, causes, versions = map(list, zip(*markers))
        found = conn.execute(f'''SELECT count(*) AS n FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[])
            AS expected(kind,id,cause,version) JOIN {physical_name(DELETED)} d
            ON (d.kind,d.resource_id,d.cause,d.xmin::text)=(expected.kind,expected.id,expected.cause,expected.version)''', (kinds, ids, causes, versions)).fetchone()['n']
        if found != len(markers):
            raise ValueError("Reviewed deletion generations changed")
    for item in items:
        if item['table'] != CREATED:
            continue
        job = conn.execute(f"""SELECT subject,actor,owner_service,state,result_ref
            FROM {tasks} WHERE kind='resource-creation' AND task_id=%s""",
                           (item['operation'],)).fetchone()
        if not job or (job['subject'], job['actor'], job['owner_service'], job['state']) != (
                item['id'], item['actor'], 'ResourceService', 'succeeded'):
            raise ValueError(f"Missing original operation for {item['id']}")
        result = job['result_ref']
        if (result.get('retired') is not True or result.get('deletion_cause') != item['cause']
                or ('receipt_digest' in item and digest(result.get('creation')) != item['receipt_digest'])):
            raise ValueError(f"Changed retirement receipt for {item['id']}")


def run(conn, action, database, reviewed=None):
    if action not in ('apply', 'dry-run', 'verify'):
        raise ValueError("Unknown migration mode")
    applying = action == 'apply'
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if applying else " READ ONLY"))
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    identity = target(conn, database)
    if applying:
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("LOCK TABLE " + ','.join(sorted(identity['relations'])) + " IN SHARE ROW EXCLUSIVE MODE")
    items = inspect(conn)
    plan = {'migration': 'plan211_resource_cleanup', 'identity': identity,
            'counts': dict(Counter(i['table'] for i in items)), 'items': items}
    if action == 'dry-run':
        return plan
    if (not reviewed or reviewed.get('identity') != identity or reviewed.get('migration') != plan['migration']
            or not isinstance(reviewed.get('items'), list)):
        raise ValueError("Reviewed database, schema or migration identity differs")
    if applying and items:
        if plan != reviewed:
            raise ValueError("Source identities or versions changed after review")
        for item in items:
            table, rid, kind = item['table'], item['id'], item['kind']
            if table == CREATED:
                retire_deleted_creation(conn, kind, rid, item['cause'])
            elif table in (DESCRIPTORS, SOURCES):
                collection = kind if table == DESCRIPTORS else 'domain_live_sources'
                with get_registry_store().writer(collection, connection=PostgresConnection(conn)) as writer:
                    if not writer.delete(collection, rid):
                        raise ValueError(f"Missing reviewed {collection}/{rid}")
        # The locked snapshot above verifies each receipt, including compound PK and version.
        conn.execute(f"""DELETE FROM {physical_name(AUTHORIZED)} a USING {physical_name(DELETED)} d
            WHERE d.kind='resident' AND d.resource_id=a.resident_id""")
        items = inspect(conn)
    if items:
        raise ValueError("Reviewed derived rows still present")
    verify_receipts(conn, reviewed['items'])
    return {'verified': True, 'identity': identity, 'counts': reviewed['counts']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('dry-run','apply','verify'))
    parser.add_argument('--database', required=True)
    parser.add_argument('--manifest', required=True, type=Path)
    args = parser.parse_args()
    dry_run = args.action == 'dry-run'
    reviewed = None if dry_run else json.loads(args.manifest.read_text())
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as conn:
        result = run(conn, args.action, args.database, reviewed)
    if dry_run:
        with args.manifest.open('x') as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write('\n')
    else:
        print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
