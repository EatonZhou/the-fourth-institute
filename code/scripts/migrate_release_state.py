"""Offline release-state conversion. Run with the target services and installer stopped."""
from __future__ import annotations

import argparse
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.release_type_fields import preservation_fields, release_fields
from management_common.portal.database import _database_schema
from management_common.canonical_json import canonical_json_digest
from management_common.tasks.schema import TERMINAL
from management_portal.hatg import installation_receipts

FEATURE_CHOICES = {'测试框架': 'test_framework', 'TAU 功能': 'tau', 'Telepus': 'telepus'}


def snapshot(before, flow_aliases=None, *, preference=False):
    value = deepcopy(before)
    categories = value.pop('categories', {}) or {}
    optional = value.pop('optional_features', {}) or {}
    projects = value.pop('projects_page', optional.get('projects'))
    if preference and 'projects_page' not in before:
        projects = 'Projects' in categories.get('business', [])
    test_view = value.pop('test_view', optional.get('test_view'))
    value.pop('legacy_mandatory_content', None)
    value.pop('feature_states_origin', None)
    value.pop('legacy_selections', None)
    if 'feature_states' not in value:
        flags = dict(optional)
        if projects is not None:
            flags['projects'] = projects
        if test_view is not None:
            flags['test_view'] = test_view
        for label, feature in FEATURE_CHOICES.items():
            group = 'tools' if label == 'Telepus' else 'tests'
            flags[feature] = label in categories.get(group, [])
        for flow in (value.get('system_lineage') or {}).get('selected') or []:
            flags['flow:' + (flow['id'] if isinstance(flow, dict) else flow)] = True
        value['feature_states'] = {key: {'included': flag, 'default_enabled': None}
                                   for key, flag in flags.items()}
    states = value['feature_states']
    if not isinstance(states, dict):
        raise ValueError('Expected feature_states object')
    # These options stopped selecting installation actions when their owners retired them.
    for retired in ('wall_scheduling', 'harness_recording', 'resident_semantic_search'):
        states.pop(retired, None)
    for alias, identity in (flow_aliases or {}).items():
        if alias not in states:
            continue
        if before.get('feature_states_origin') != 'legacy_selection_fields' and 'feature_states' in before:
            continue
        intent = states.pop(alias)
        if identity in states:
            states[identity]['included'] = states[identity].get('included') is True or intent.get('included') is True
        else:
            states[identity] = intent
    if 'attachments' not in value:
        attachments = {}
        for group in ('docs', 'tests', 'tools'):
            items = []
            for label in categories.get(group, []):
                if label in FEATURE_CHOICES or label in ('runbooks', '许可证与第三方声明'):
                    continue
                if label == '规范索引':
                    value.setdefault('document_indexes', {}).setdefault('SPEC.md', {})['pending_legacy'] = True
                elif label == 'Test Workbench':
                    value['pending_test_view'] = True
                else:
                    items.append('测试用例' if label == '公开版本测试用例' else label)
            attachments[group] = list(dict.fromkeys(items))
        value['attachments'] = attachments
    extras = [item for item in categories.get('base', []) if item not in
              ('后台服务', 'Home', 'Resource', 'Society', '登录与账号', '管理页', 'Lineage')]
    if extras:
        value['notes'] = '\n\n'.join(filter(None, [value.get('notes'), '\n'.join(extras)]))
    if 'target_platforms' not in value or value.get('target_platforms_source') == 'legacy-linux':
        value.setdefault('target_platforms', ['linux'])
        from management_common.distribution.targets import normalize_targets
        targets = normalize_targets(value['target_platforms'])
        value['target_platforms_source'] = 'default' if targets == ['linux'] else 'explicit'
    release_fields(value)
    frozen = value.get('resource_dependencies')
    if isinstance(frozen, dict) and 'input_sha256' in frozen:
        from management_portal.distribution.resource_dependencies import input_digest
        # Old and new signatures cover the same business fields. Only the owner
        # may change their representation after checking the existing digest.
        previous = {**value, 'document_indexes': before.get('document_indexes')}
        if input_digest(previous) != frozen['input_sha256']:
            raise ValueError('Frozen dependency selection differs from its recorded inputs')
        frozen['input_sha256'] = input_digest(value)
    return value


def has_table(c, schema, table):
    name = sql.Identifier(schema, table).as_string(c)
    return c.execute('SELECT to_regclass(%s) AS relation', (name,)).fetchone()['relation'] is not None


def select_table(c, schema, table):
    if not has_table(c, schema, table):
        return False
    # Keep all unqualified maintenance statements inside the selected owner's schema.
    c.execute(sql.SQL('SET LOCAL search_path TO pg_catalog, {}, pg_temp').format(sql.Identifier(schema)))
    return True


def migrate_installations(c, schema=str):
    if not select_table(c, schema('distribution_installation'), 'feature_initializations'):
        return 0
    c.execute('LOCK TABLE feature_initializations IN ACCESS EXCLUSIVE MODE')
    with c.cursor(row_factory=dict_row) as cursor:
        installation_receipts.install(cursor, schema_name=schema)
        rows = cursor.execute('SELECT id,evidence FROM feature_initializations').fetchall()
        names = {'ordinary_lineage_events.v1': 'selected_lineage_events',
                 'ordinary_lineage_events.v2': 'ordinary_lineage_events'}
        for row in rows:
            installation_receipts.commit(cursor, names.get(row['id'], row['id']), row['evidence'], schema_name=schema)
        receipts = installation_receipts.completed(cursor, schema_name=schema)
        if any(receipts.get(names.get(row['id'], row['id'])) != row['evidence'] for row in rows):
            raise ValueError('Installation receipts differ from the original evidence')
        cursor.execute('DROP TABLE feature_initializations')
    return len(rows)


def flow_aliases(c, schema=str):
    from management_portal.distribution.features import SWITCH_KEYS, SYSTEM
    if not select_table(c, schema('society'), 'lineage_components'):
        return {}
    rows = c.execute("""SELECT component.node_id,component.client_key,member.function_block_id
        FROM lineage_components component
        JOIN lineage_nodes node ON node.node_id=component.node_id
        LEFT JOIN function_block_elements member ON member.element_id=node.node_id
        WHERE node.lineage_id=%s AND component.client_key=ANY(%s)""", (SYSTEM, list(SWITCH_KEYS)))
    return {'flow:' + (r['function_block_id'] or r['node_id']): SWITCH_KEYS[r['client_key']] for r in rows}


SCHEMA_LABELS = (('society', 'lineage_meta', 'tfi.lineage-data.v66'),
          ('agent', 'agent_store_meta', 'tfi.agent-data.v20'),
          ('resource_registry', 'registry_meta', 'tfi.resource-registry.v2'),
          ('resource_release', 'resource_index_meta', 'tfi.resource-index-store.v1'))


def migrate_schema_rows(c, schema=str):
    updated = 0
    for domain, table, tag in SCHEMA_LABELS:
        if has_table(c, schema(domain), table):
            updated += c.execute(sql.SQL("UPDATE {} SET value=%s WHERE key='schema' AND value=%s")
                                 .format(sql.Identifier(schema(domain), table)), (tag.rsplit('.v', 1)[0], tag)).rowcount
    return updated


OWNED_JSON_FIELDS = (
    ('society.effect_work', 'checkpoint_json', ['schema'], 'tfi.effect-script-journal.v1'),
    ('society.lineage_shared_state', 'cells_json', ['schema'], 'tfi.hatg-graph-state.v1'),
    ('society.lineage_shared_state', 'cells_json', ['cells', 'runtime_capacity_alerts', 'schema'], 'tfi.capacity-alerts.v1'),
    ('society.lineage_human_notifications', 'notifications_json', ['schema'], 'tfi.hatg-human-notifications.v1'),
    ('society.lineage_resource_projection', 'projection_json', ['schema'], 'tfi.lineage-resource-projection.v1'),
    ('execution_runtime.execution_input_controls', 'input_json', ['schema'], 'tfi.execution-input-control.v1'),
    ('execution_runtime.execution_input_controls', 'input_json', ['schema'], 'tfi.execution-turn-settings-control.v1'),
    ('execution_runtime.executions', 'result_json', ['error_details', 'provider_transport', 'schema'], 'tfi.provider-transport.v1'),
    ('resource_registry.repo_records', 'document_json', ['schema'], 'tfi.repo.v1'),
    ('resource_registry.article_registration_records', 'document_json', ['schema'], 'tfi.article.v1'),
    ('resource_registry.device_records', 'document_json', ['schema'], 'tfi.device.v1'),
    ('workbenches.versions', 'manifest', ['schema'], 'tfi.projection.v2'),
    ('resource_registry.registration_control_records', 'document_json', ['schema'], 'tfi.resource-auto-ignores.v1'),
    ('resource_registry.registration_control_records', 'document_json', ['schema'], 'tfi.repo-registration-recovery.v1'),
    ('resource_registry.discovery_descriptors', 'document_json', ['schema'], 'tfi.collaboration-descriptor.v2'),
    ('society.lineage_program_work', 'payload', ['packet', 'schema'], 'tfi.hatg-packet.v1'),
    ('paper.deep_read_jobs', 'resident_handoff', ['schema'], 'tfi.paper-resident-input.v1'),
    ('permission.schemes', 'document', ['schema'], 'tfi.permission-scheme.v2'),
    ('permission.scheme_instances', 'rules', ['schema'], 'tfi.permission-scheme.v2'),
    ('permission.scheme_sources', 'rules', ['schema'], 'tfi.permission-scheme.v2'),
)


def migrate_owned_json_fields(c, schema=str):
    # Only these columns and paths are written by the corresponding state owners.
    changed = 0
    for table, column, path, old in OWNED_JSON_FIELDS:
        domain, name = table.split('.')
        if not has_table(c, schema(domain), name):
            continue
        query = sql.SQL('UPDATE {table} SET {col}=jsonb_set({col},%s,to_jsonb(%s::text),false) '
                        'WHERE {col}#>>%s=%s').format(table=sql.Identifier(schema(domain), name),
                                                       col=sql.Identifier(column))
        params = (path, old.rsplit('.v', 1)[0], path, old)
        if table not in {'resource_registry.repo_records', 'resource_registry.article_registration_records'}:
            changed += c.execute(query, params).rowcount
            continue
        from management_common.directory import dependencies
        from management_common.postgres.database import PostgresConnection, _portal_row_factory
        from management_portal.resources.registry_directory_records import refresh_directory_dependency
        if schema('directory_lifecycle') != _database_schema('directory_lifecycle'):
            raise ValueError('Select the target instance for directory dependency maintenance')
        previous_factory = c.row_factory
        try:
            c.row_factory = _portal_row_factory
            connection = PostgresConnection(c)
            dependencies.prepare_write(connection)
            records = c.execute(query + sql.SQL(' RETURNING collection, document_id, document_json'), params)
            for collection, identity, document in records.fetchall():
                refresh_directory_dependency(connection, collection, identity, document)
                changed += 1
        finally:
            c.row_factory = previous_factory
    return changed


def migrate_published_permissions(c, schema=str):
    if not select_table(c, schema('permission'), 'published_builtins'):
        return 0
    changed = 0
    for row in c.execute('SELECT singleton,documents,decisions,digest FROM published_builtins FOR UPDATE'):
        documents = deepcopy(row['documents'])
        for document in documents.values():
            if document.get('schema') == 'tfi.permission-scheme.v2':
                document['schema'] = 'tfi.permission-scheme'
        if documents == row['documents']:
            continue
        material = {'documents': row['documents'], 'decisions': row['decisions']}
        if canonical_json_digest(material) != row['digest']:
            raise ValueError('Published permission rules differ from their digest')
        digest = canonical_json_digest({**material, 'documents': documents})
        changed += c.execute('UPDATE published_builtins SET documents=%s,digest=%s WHERE singleton=%s',
                             (Jsonb(documents), digest, row['singleton'])).rowcount
    return changed


def migrate_preservation(c, schema=str, *, apply=True):
    if not select_table(c, schema('agent'), 'agent_artifacts'):
        return 0
    from management_portal.execution.context.preservation import _digest
    rows = c.execute("""SELECT operation_id,content,metadata FROM agent_artifacts
        WHERE kind='artifact' AND metadata->>'kind'='session_preservation'"""
                     + (' FOR UPDATE' if apply else ''))
    changed = 0
    for row in rows.fetchall():
        before = row['content']['prepared']
        after = deepcopy(before)
        preservation_fields(after)
        if (before.get('receipt_id') != row['operation_id'] or after.get('schema') != 'tfi.context-preservation'
                or after['seed'].get('schema') != 'tfi.provider-context-seed'):
            raise ValueError('Unknown context receipt identity or schema')
        digest = _digest(after)
        stored = row['metadata'].get('prepared_sha256')
        if before == after and digest == stored:
            continue
        # Earlier conversions changed the labels but retained the original hash preimage.
        original = {**after, 'schema': 'tfi.context-preservation.v1',
                    'seed': {**after['seed'], 'schema': 'tfi.provider-context-seed.v1'}}
        if stored not in {_digest(original), _digest(before)}:
            raise ValueError('Context receipt content differs from its issued digest')
        if not apply:
            changed += 1
            continue
        changed += c.execute("UPDATE agent_artifacts SET content=jsonb_set(content,'{prepared}',%s), "
                             "metadata=jsonb_set(metadata,'{prepared_sha256}',%s) WHERE operation_id=%s",
                             (Jsonb(after), Jsonb(digest), row['operation_id'])).rowcount
    return changed


def migrate_paper_labels(c, schema=str):
    changed = 0
    if select_table(c, schema('paper'), 'collector_jobs'):
        changed += c.execute("UPDATE collector_jobs SET collector_contract='tfi.paper.collector' "
                             "WHERE collector_contract='tfi.paper.collector.v2'").rowcount
    if select_table(c, schema('business_tasks'), 'tasks'):
        changed += c.execute("""UPDATE tasks SET payload=jsonb_set(payload,
        '{run_data,summary_input,schema}', '"tfi.paper-summary-input"', false)
        WHERE kind='paper-summary' AND payload#>>'{run_data,summary_input,schema}'='tfi.paper-summary-input.v1'""").rowcount
    return changed


def migrate_effect_references(c, schema=str):
    if not select_table(c, schema('society'), 'effect_work'):
        return 0
    changed = 0
    rows = c.execute("""SELECT lineage_id, activation_key, checkpoint_json FROM effect_work
        WHERE jsonb_path_exists(checkpoint_json,
            '$.calls.*.result_artifact.schema ? (@ == "tfi.effect-artifact.v1")') FOR UPDATE""")
    for row in rows.fetchall():
        record = row['checkpoint_json']
        for call in record['calls'].values():
            reference = call.get('result_artifact') if isinstance(call, dict) else None
            if isinstance(reference, dict) and reference.get('schema') == 'tfi.effect-artifact.v1':
                reference['schema'] = 'tfi.effect-artifact'
        changed += c.execute('UPDATE effect_work SET checkpoint_json=%s WHERE lineage_id=%s AND activation_key=%s',
                             (Jsonb(record), row['lineage_id'], row['activation_key'])).rowcount
    return changed


def migrate_snapshots(c, schema=str):
    changed = 0
    distribution = schema('distribution')
    aliases = flow_aliases(c, schema) if any(has_table(c, distribution, name) for name in
                                              ('configurations', 'runs', 'page_preferences')) else {}
    for rel, key, column in [('configurations', 'config_id', 'snapshot'), ('runs', 'run_id', 'snapshot'),
                             ('page_preferences', 'actor', 'value')]:
        if not select_table(c, distribution, rel):
            continue
        table = sql.Identifier(distribution, rel)
        c.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(table))
        if rel == 'runs':
            c.execute('ALTER TABLE runs ADD COLUMN IF NOT EXISTS original_selection_sha256 TEXT')
        elif rel == 'configurations':
            c.execute('ALTER TABLE configurations DROP COLUMN IF EXISTS revision')
        if rel == 'runs' and c.execute("""SELECT 1 FROM information_schema.columns WHERE
            table_schema=%s AND table_name='runs' AND column_name='provenance'""", (distribution,)).fetchone():
            changed += c.execute("""UPDATE runs SET provenance=jsonb_set(
                provenance,'{target_origin}','"default"') WHERE provenance->>'target_origin'='legacy-effective-linux'""").rowcount
        for row in c.execute(sql.SQL('SELECT {},{} FROM {}').format(sql.Identifier(key), sql.Identifier(column), table)).fetchall():
            before = row[column]
            if rel == 'page_preferences':
                # Pending submissions contain exact request bodies for idempotent retries.
                if not isinstance(before.get('checklist'), dict):
                    continue
                after = {**before, 'checklist': snapshot(before['checklist'], aliases, preference=True)}
            else:
                after = snapshot(before, aliases)
            if before == after:
                continue
            if rel == 'runs':
                c.execute('UPDATE runs SET original_selection_sha256=coalesce(original_selection_sha256,%s) '
                          'WHERE run_id=%s', (canonical_json_digest(before, allow_nan=False), row[key]))
            updated = c.execute(sql.SQL('UPDATE {} SET {}=%s WHERE {}=%s RETURNING {}').format(
                table, sql.Identifier(column), sql.Identifier(key), sql.Identifier(column)), (Jsonb(after), row[key])).fetchone()
            if updated[column] != after:
                raise ValueError(f'{rel} readback differs')
            changed += 1
    return changed


def migrate_publications(c, schema=str):
    domain = schema('business_tasks')
    if not has_table(c, domain, 'tasks'):
        return 0
    table = sql.Identifier(domain, 'tasks')
    c.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(table))
    bad = c.execute(sql.SQL("""SELECT count(*) AS n FROM {} WHERE result_ref ? 'legacy_content_acknowledged'
        AND (kind NOT IN ('society.followup','society.resident_terminal') OR ended_at IS NULL
             OR state NOT IN {} OR payload <> '{{}}'::jsonb)""").format(table, sql.SQL(TERMINAL))).fetchone()
    if bad['n']:
        raise ValueError('An acknowledged task has live inputs, an unexpected kind, or no terminal timestamp')
    return c.execute(sql.SQL("""UPDATE {} SET result_ref=result_ref-'legacy_content_acknowledged',
        payload=jsonb_build_object('publication_id',task_id)
        WHERE result_ref ? 'legacy_content_acknowledged'""").format(table)).rowcount


def migrate_snapshot_views(c, schema=str):
    from management_portal.society_service.lineage import release_snapshot
    # The view has no durable rows. PostgreSQL rolls back the entire replacement
    # if a downstream view depends on its old OID or a column still has a user.
    society = schema('society')
    view_schema = release_snapshot._view_schema(society)
    changes = 0
    old = c.execute("""SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema=%s AND table_name='families'
        AND column_name IN ('auto_migrate','auto_migrate_priority')""", (view_schema,)).fetchall()
    if old:
        from scripts.release_snapshot_grants import replace_family_view
        replace_family_view(c, release_snapshot, society, view_schema)
        changes += 1
    for owner, table, kind in ((view_schema, 'structure_facade_members', sql.SQL('VIEW')),
                               (society, 'facade_members', sql.SQL('TABLE'))):
        if not has_table(c, owner, table):
            continue
        relation = sql.Identifier(owner, table)
        if c.execute(sql.SQL('SELECT 1 FROM {} LIMIT 1').format(relation)).fetchone():
            raise ValueError(f'Cannot remove populated retired relation {owner}.{table}')
        c.execute(sql.SQL('DROP {} {}').format(kind, relation))
        changes += 1
    if select_table(c, schema('society'), 'families'):
        for column in ('auto_migrate', 'auto_migrate_priority'):
            if c.execute("""SELECT 1 FROM information_schema.columns WHERE table_schema=%s
                AND table_name='families' AND column_name=%s""", (society, column)).fetchone():
                active = (sql.SQL('auto_migrate IS TRUE') if column == 'auto_migrate' else
                          sql.SQL('cardinality(auto_migrate_priority) > 0'))
                if c.execute(sql.SQL('SELECT 1 FROM families WHERE {} LIMIT 1').format(active)).fetchone():
                    raise ValueError('Inspect active Family migration settings before retiring ' + column)
                c.execute(sql.SQL('ALTER TABLE families DROP COLUMN {}').format(sql.Identifier(column)))
                changes += 1
    return changes


def migrate_templates(c, schema=str):
    if not select_table(c, schema('templates'), 'builtin_template_sources'):
        return 0
    from scripts.maintenance.embed_family_duties import migrate
    report = migrate(c, society_schema=schema('society'))
    return sum(len(v) if isinstance(v,list) else v for v in report.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--service', required=True, help='target PostgreSQL service from pg_service.conf')
    parser.add_argument('--namespace', default='', help='database namespace from the target Portal instance')
    parser.add_argument('--apply', action='store_true', help='commit the migration after validating its replay')
    args = parser.parse_args()
    schema = partial(_database_schema, namespace=args.namespace)
    with psycopg.connect(service=args.service, row_factory=dict_row) as c:
        with c.transaction(force_rollback=not args.apply):
            c.execute("SET LOCAL lock_timeout='5s'")
            c.execute('SET LOCAL row_security=off')
            domains = ('distribution', 'society', 'agent', 'paper', 'permission', 'business_tasks', 'execution_runtime',
                       'templates', 'distribution_installation', 'resource_registry', 'workbenches', 'resource_release')
            if not c.execute('SELECT 1 FROM pg_namespace WHERE nspname=ANY(%s) LIMIT 1',
                             ([schema(name) for name in domains],)).fetchone():
                raise ValueError('No matching release-state schemas for the selected service and namespace')
            operations = (migrate_snapshots, migrate_schema_rows, migrate_owned_json_fields,
                          migrate_published_permissions, migrate_preservation, migrate_paper_labels, migrate_effect_references,
                          migrate_publications, migrate_installations, migrate_templates, migrate_snapshot_views)
            counts = {op.__name__: op(c, schema) for op in operations}
            if any(op(c, schema) for op in operations):
                raise ValueError('Second pass still changed release state')
    print(json.dumps({'committed': args.apply, 'namespace': args.namespace, 'changed': counts}))


if __name__ == '__main__':
    main()
