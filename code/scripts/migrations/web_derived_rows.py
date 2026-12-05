"""Reconcile Web-owned rows during the offline state migration. See --help."""
import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from management_common.portal.database import portal_database_url
from management_common.state.registry import physical_name
from management_portal.identity.avatar_database import KIND_CHECK, VALUE_CHECK
from management_portal.identity.derived_rows import RULES as PRESENTATION
from management_portal.workbench.derived_rows import RULES as WORKBENCH

AVATARS = 'portal_avatars.avatars'
MARKERS = 'resource_registry.deleted_identities'
LIVE = {
    'resident': ('society.residents', 'resident_id'),
    'lineage': ('society.lineages', 'lineage_id'),
    'node': ('society.lineage_nodes', 'node_id'),
    'user': ('portal_identity.user_accounts', 'username'),
    'workbench': ('workbenches.apps', 'id'),
    'paper': ('resource_registry.content_directory_records', 'document_id'),
    'project': ('resource_registry.project_registration_records',
                "jsonb_array_elements(document_json->'projects')->>'id'"),
}


def targets(kind):
    if kind == '*':
        # Shared resource addresses have a type prefix; project names and usernames
        # may collide with them. Verify the marker and the reusable article generation.
        return (f"(SELECT d.kind,d.resource_id,d.cause FROM {physical_name(MARKERS)} d "
                "WHERE d.cause<>'' AND substring(d.resource_id from "
                "'^([a-z][a-z_0-9]*)_[0-9a-f]{12}$')=d.kind "
                f"AND NOT EXISTS (SELECT FROM {physical_name('resource_registry.content_directory_records')} c "
                "WHERE c.document_id=d.resource_id) "
                f"AND EXISTS (SELECT FROM {physical_name('portal_ui.favorites')} f WHERE "
                "f.surface='resource' AND split_part(f.target_id,'/',1)=d.resource_id))")
    table, field = LIVE[kind]
    extra = " WHERE document_id='projects'" if kind == 'project' else ''
    return (f"(SELECT d.kind,d.resource_id,d.cause FROM {physical_name(MARKERS)} d "
            f"WHERE d.kind='{kind}' AND d.resource_id<>'' AND d.cause<>'' "
            f"AND NOT EXISTS (SELECT 1 FROM (SELECT {field} AS id FROM "
            f"{physical_name(table)}{extra}) live WHERE live.id=d.resource_id))")


def fingerprint(conn, table, where):
    # No private row contents leave PostgreSQL.
    return list(conn.execute(f"""SELECT count(*), encode(sha256(convert_to(
        coalesce(string_agg(h,'' ORDER BY h),''),'UTF8')),'hex')
        FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') h
              FROM {table} t WHERE {where}) fingerprints""").fetchone())


def rules():
    from management_portal.features.registry import FEATURES
    if any(f.key == 'telepus' for f in FEATURES):
        from management_portal.features.telepus.derived_rows import RULES as telepus
        return (*PRESENTATION, *WORKBENCH, *telepus)
    return (*PRESENTATION, *WORKBENCH)


def conditions(items):
    for n, rule in enumerate(items):
        yield f'{n}.{rule.kind}/{rule.table}', physical_name(rule.table), rule.matches(targets(rule.kind))
    yield 'legacy-avatar', physical_name(AVATARS), "t.kind='deleted'"
    # FK children of a removed lineage binding, including live event targets.
    parent = physical_name('workbenches.bindings')
    yield 'binding-children', physical_name('workbenches.binding_targets'), (
        f'EXISTS (SELECT FROM {parent} b JOIN {targets("lineage")} d ON d.resource_id=b.lineage_id '
        'WHERE (b.app_id,b.revision,b.alias)=(t.app_id,t.revision,t.alias))')


def snapshot(conn, items):
    table = physical_name(AVATARS)
    checks = dict(conn.execute("""SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid=%s::regclass AND convalidated AND conname IN ('avatars_check','avatars_kind_check')""",
        (table,)).fetchall())
    if len(checks) != 2:
        raise ValueError('Unexpected avatar checks')
    if conn.execute(f"""SELECT EXISTS (SELECT FROM {physical_name('business_tasks.tasks')}
        WHERE kind LIKE 'deletion-cleanup.%' AND state NOT IN ('succeeded','cancelled')
        AND (payload->'effects' ? 'avatar' OR NOT payload->'steps' ? 'presentation:*'))""").fetchone()[0]:
        raise ValueError('Finish pending deletion tasks with frozen pre-migration cleanup steps')
    identity = conn.execute("""SELECT current_database(),current_user,system_identifier::text,
        (SELECT oid::text FROM pg_database WHERE datname=current_database())
        FROM pg_control_system()""").fetchone()
    for name in {r.table for r in items}:
        needed = {'SELECT'} | {'UPDATE' if r.reset else 'DELETE' for r in items if r.table == name}
        if not all(conn.execute("SELECT has_table_privilege(current_user,%s,%s)",
                                (physical_name(name), right)).fetchone()[0] for right in needed):
            raise PermissionError(name)
    if not conn.execute('SELECT pg_has_role(current_user,relowner,\'USAGE\') FROM pg_class WHERE oid=%s::regclass',
                        (table,)).fetchone()[0]:
        raise PermissionError('Avatar table owner required')
    definition = [(r.table, r.kind, r.predicate, r.reset, targets(r.kind)) for r in items]
    rules_hash = hashlib.sha256(json.dumps(definition).encode()).hexdigest()
    return dict(protocol='web-derived-v3', rules_hash=rules_hash, identity=list(identity), avatar_table=table, checks=checks,
                generations={k:fingerprint(conn,targets(k),'true') for k in (*LIVE, '*')},
                rows={key:fingerprint(conn,rel,where) for key,rel,where in conditions(items)})


def complete(report):
    return (all(count == 0 for count, _ in report['rows'].values())
            and all("'deleted'" not in check for check in report['checks'].values()))


def same_target(current, expected):
    return all(current[key] == expected.get(key)
               for key in ('protocol', 'rules_hash', 'identity', 'avatar_table'))


def migrate(conn, expected=None):
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ' + (' READ ONLY' if expected is None else ''))
    items = rules()
    if expected is not None:
        names = {r.table for r in items} | {AVATARS, MARKERS, 'business_tasks.tasks', *(v[0] for v in LIVE.values())}
        conn.execute('LOCK TABLE ' + ','.join(physical_name(n) for n in sorted(names)) + ' IN SHARE ROW EXCLUSIVE MODE NOWAIT')
    current = snapshot(conn, items)
    if expected is None:
        return current
    if same_target(current, expected) and complete(current):
        return current
    if current != expected:
        raise ValueError('Reviewed snapshot differs from this database, role, schema, generation or row version')
    for rule in items:
        rule.mutate(conn, targets(rule.kind))
    table = physical_name(AVATARS)
    conn.execute(f"DELETE FROM {table} WHERE kind='deleted'")
    if "'deleted'" in current['checks']['avatars_kind_check']:
        conn.execute(f'ALTER TABLE {table} DROP CONSTRAINT avatars_check, DROP CONSTRAINT avatars_kind_check, '
                     f'ADD CONSTRAINT avatars_check {VALUE_CHECK}, ADD CONSTRAINT avatars_kind_check {KIND_CHECK}')
    after = snapshot(conn, items)
    if not complete(after):
        raise RuntimeError('Residual Web state, rolling back')
    return after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['dry-run', 'rehearse', 'apply', 'verify'])
    parser.add_argument('manifest',type=Path,help='dry-run output or reviewed apply input')
    args = parser.parse_args()
    expected = None if args.mode == 'dry-run' else json.loads(args.manifest.read_text())
    if args.mode != 'dry-run' and (not isinstance(expected, dict) or
            not {'protocol','rules_hash','identity','avatar_table','checks','rows','generations'} <= expected.keys()):
        parser.error('A complete reviewed dry-run manifest is required')
    with psycopg.connect(portal_database_url()) as conn:
        if args.mode == 'verify':
            report = migrate(conn)
            if not same_target(report, expected) or not complete(report):
                raise ValueError('Web cleanup acceptance failed')
        else:
            report = migrate(conn, expected)
            if args.mode == 'rehearse':
                conn.rollback()
    if args.mode=='dry-run':
        args.manifest.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    else:
        print(json.dumps(report,ensure_ascii=False))


if __name__ == '__main__':
    main()
