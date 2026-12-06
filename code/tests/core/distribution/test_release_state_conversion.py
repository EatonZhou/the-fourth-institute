"""Offline conversion on an independent target and replay against its durable facts."""
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from management_common.canonical_json import canonical_json_digest
from management_portal.distribution.service import _matches_selection
from scripts import migrate_release_state as migration
from scripts.audit_release_type_tags import counts
from tests.support.distribution_application_flows_test_support import distribution_target_dsn


def test_offline_conversion_rolls_back_and_replays(distribution_target_dsn, monkeypatch):
    original = {'categories': {'tests': ['TAU 功能', 'Test Workbench'], 'tools': ['Telepus']},
                'projects_page': True, 'notes': 'tfi.application-target.v1'}
    with psycopg.connect(distribution_target_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute('CREATE SCHEMA distribution')
        c.execute('CREATE TABLE distribution.runs(run_id text PRIMARY KEY,snapshot jsonb NOT NULL,request_hash text)')
        c.execute('INSERT INTO distribution.runs VALUES(%s,%s,%s)', ('abc', Jsonb(original), 'original-input'))
        c.execute('CREATE TABLE distribution.page_preferences(actor text PRIMARY KEY,value jsonb NOT NULL)')
        c.execute('INSERT INTO distribution.page_preferences VALUES(%s,%s)',
                  ('user', Jsonb({'checklist': original, 'submission': {'snapshot': original}})))
        c.execute('CREATE SCHEMA business_tasks')
        c.execute("CREATE TABLE business_tasks.tasks(kind text,payload jsonb,result_ref jsonb,ended_at timestamptz,task_id text DEFAULT 'stable-id',state text DEFAULT 'succeeded')")
        c.execute("""INSERT INTO business_tasks.tasks VALUES('society.followup','{}',
                  '{"legacy_content_acknowledged":true,"kept":true}',NULL)""")
        with pytest.raises(ValueError, match='terminal timestamp'), c.transaction():
            migration.migrate_snapshots(c)
            migration.migrate_publications(c)
        assert c.execute('SELECT snapshot FROM distribution.runs').fetchone()['snapshot'] == original
        c.execute('UPDATE business_tasks.tasks SET ended_at=now()')
        with c.transaction():
            assert migration.migrate_snapshots(c) == 2
            assert migration.migrate_publications(c) == 1
            assert migration.migrate_snapshots(c) == migration.migrate_publications(c) == 0
        run = c.execute('SELECT * FROM distribution.runs').fetchone()
        assert run['request_hash'] == 'original-input'
        assert _matches_selection(run, {'selection_sha256': canonical_json_digest(original, allow_nan=False)})
        assert not _matches_selection(run, {'selection_sha256': 'unrelated'})
        assert run['snapshot']['feature_states']['projects']['included']
        assert run['snapshot']['pending_test_view']
        assert run['snapshot']['notes'] == original['notes']
        prefs = c.execute('SELECT value FROM distribution.page_preferences').fetchone()['value']
        assert prefs['checklist'] == run['snapshot']
        assert prefs['submission'] == {'snapshot': original}
        assert c.execute('SELECT result_ref FROM business_tasks.tasks').fetchone()['result_ref'] == {'kept': True}
        from management_portal.society_service import publication_tasks
        monkeypatch.setattr(publication_tasks, 'table', lambda: 'business_tasks.tasks')
        assert not publication_tasks.stage(c, 'society.followup', 'stable-id', {'operation': 'previous'}, 'resident')
        c.execute("UPDATE business_tasks.tasks SET payload='{}'")
        def assert_checked(*args, **kwargs):
            raise ValueError('normal admission conflict')
        monkeypatch.setattr(publication_tasks.store, 'enqueue', assert_checked)
        with pytest.raises(ValueError, match='normal admission conflict'):
            publication_tasks.stage(c, 'society.followup', 'stable-id', {'operation': 'other'}, 'resident')


def test_retired_selection_preserves_public_scope():
    assert migration.snapshot({'optional_features': {'projects': True}})['feature_states']['projects']['included']
    old = {'categories': {'business': ['Projects']}}
    assert 'projects' not in migration.snapshot(old)['feature_states']
    assert migration.snapshot(old, preference=True)['feature_states']['projects']['included']
    assert 'wall_scheduling' not in migration.snapshot({'optional_features': {'wall_scheduling': False}})['feature_states']
    saved = {'optional_features': {'wall_scheduling': True, 'wall': True},
             'target_platforms_source': 'legacy-linux', 'target_platforms': ['windows']}
    converted = migration.snapshot(saved)
    assert 'wall_scheduling' not in converted['feature_states']
    assert converted['feature_states']['wall']['included']
    assert converted['target_platforms'] == ['windows']
    assert converted['target_platforms_source'] == 'explicit'



def test_tag_audit_preserves_text_and_counts_nested_types(distribution_target_dsn):
    with psycopg.connect(distribution_target_dsn) as c:
        c.execute('CREATE SCHEMA fixtures')
        c.execute('CREATE TABLE fixtures.records(body jsonb)')
        doc = {'schema': 'tfi.example.v1', 'list': [{'schema': 'tfi.example.v1'}],
               'message': 'tfi.example.v1', 'origin': {'schema': 'tfi.message-origin.v2'}}
        c.execute('INSERT INTO fixtures.records VALUES(%s)', (Jsonb(doc),))
        with pytest.raises(ValueError, match='Unknown physical schema'):
            counts(c, ['misspelled'])
        assert counts(c, ['fixtures']) == [{'schema': 'fixtures', 'table': 'records', 'column': 'body',
                                            'type': 'tfi.example.v1', 'count': 2}]



def test_seed_file_conversion_preserves_owners_and_is_repeatable(tmp_path):
    import json
    from scripts.migrate_release_manifest import migrate
    path = tmp_path / 'fixture.json'
    original = {'schema': 'tfi.minimal-seed-source.v1', 'knowledge_project': 'P',
                'projects': [{'id': 'P'}], 'knowledge': [{'path': 'knowledge/doc.md', 'sha256': 'old'}],
                'examples': [{'project': 'P', 'path': 'examples/a.py', 'destination': 'workspace/a.py', 'sha256': 'old'}]}
    path.write_text(json.dumps(original))
    path.chmod(0o640)
    assert migrate(path)
    assert json.loads(path.read_text()) == original
    assert migrate(path, apply=True)
    actual = json.loads(path.read_text())
    assert actual['projects'] == original['projects'] and actual['knowledge_project'] == 'P'
    assert actual['examples'] == [{'project': 'P', 'path': 'examples/a.py', 'destination': 'workspace/a.py'}]
    assert path.stat().st_mode & 0o777 == 0o640
    assert not migrate(path, apply=True)


def test_receipt_and_permissions_keep_their_issued_fingerprints(distribution_target_dsn):
    from management_portal.execution.context.preservation import _digest
    from management_portal.permission_system.scheme.repository import source_digest
    old = {'schema': 'tfi.context-preservation.v1', 'receipt_id': 'receipt',
           'seed': {'schema': 'tfi.provider-context-seed.v1', 'prompt': 'tfi.context-preservation.v1'}}
    doc = {'schema': 'tfi.permission-scheme.v2', 'scheme_id': 'default', 'trees': {}, 'entries': []}
    with psycopg.connect(distribution_target_dsn, row_factory=dict_row) as c:
        c.execute('CREATE SCHEMA agent')
        c.execute('CREATE TABLE agent.agent_artifacts(operation_id text primary key,kind text,content jsonb,metadata jsonb)')
        c.execute('INSERT INTO agent.agent_artifacts VALUES(%s,%s,%s,%s)', ('receipt', 'artifact', Jsonb({'prepared': old}),
                  Jsonb({'kind': 'session_preservation', 'prepared_sha256': _digest(old)})))
        c.execute('CREATE SCHEMA permission')
        c.execute('CREATE TABLE permission.published_builtins(singleton boolean,documents jsonb,decisions jsonb,digest text)')
        prior = {'documents': {'default': doc}, 'decisions': {}}
        c.execute('INSERT INTO permission.published_builtins VALUES(true,%s,%s,%s)',
                  (Jsonb(prior['documents']), Jsonb({}), canonical_json_digest(prior)))
        assert migration.migrate_preservation(c, apply=False) == 1
        assert migration.migrate_preservation(c) == migration.migrate_published_permissions(c) == 1
        assert migration.migrate_preservation(c) == migration.migrate_published_permissions(c) == 0
        row = c.execute('SELECT content,metadata FROM agent.agent_artifacts').fetchone()
        current = row['content']['prepared']
        assert current['schema'] == 'tfi.context-preservation'
        assert current['seed'] == {**old['seed'], 'schema': 'tfi.provider-context-seed'}
        assert _digest(current) == row['metadata']['prepared_sha256'] == canonical_json_digest(current, allow_nan=False)
        assert _digest(current) != _digest(old)
        # A partially converted database may already have canonical labels and the old hash.
        c.execute("UPDATE agent.agent_artifacts SET metadata=jsonb_set(metadata,'{prepared_sha256}',%s)",
                  (Jsonb(_digest(old)),))
        assert migration.migrate_preservation(c) == 1
        assert migration.migrate_preservation(c) == 0
        c.execute("UPDATE agent.agent_artifacts SET metadata=jsonb_set(metadata,'{prepared_sha256}',%s)",
                  (Jsonb('unrelated'),))
        with pytest.raises(ValueError, match='digest'):
            migration.migrate_preservation(c)
        updated = c.execute('SELECT * FROM permission.published_builtins').fetchone()
        assert updated['documents']['default'] == {**doc, 'schema': 'tfi.permission-scheme'}
        assert source_digest(updated['documents']['default']) == source_digest(doc)
        assert updated['digest'] == canonical_json_digest({'documents': updated['documents'], 'decisions': {}})


def test_owner_files_preserve_content_and_replay(tmp_path):
    from scripts.migrate_release_manifest import migrate
    records = {
        'modules.yaml': b'schema: tfi.portal-architecture.v1\n# tfi.portal-architecture.v1\n',
        'analysis.md': b'---\r\nschema: tfi.paper_analysis.v1\r\npaper_id: paper_0123456789ab\r\n---\r\nbody tfi.paper_analysis.v1\r\n',
        'tau-browser-observations.jsonl': b'{"schema":"tfi.tau-browser-observation.v1","capture_id":"abc","observed_at_ms":3,"data":"tfi.tau-browser-observation.v1"}\n',
    }
    for name, original in records.items():
        path = tmp_path / name
        path.write_bytes(original)
        assert migrate(path)
        assert path.read_bytes() == original
        assert migrate(path, apply=True)
        assert path.read_bytes() == original.replace(b'.v1', b'', 1)
        assert not migrate(path, apply=True)


@pytest.mark.parametrize('namespace', ['', 'bundle'])
def test_maintenance_entrypoint_preview_commit_and_replay(distribution_target_dsn, tmp_path, namespace):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    from psycopg.conninfo import conninfo_to_dict
    config = tmp_path / 'pg_service.conf'
    config.write_text('[fixture]\n' + ''.join(f'{k}={v}\n' for k, v in conninfo_to_dict(distribution_target_dsn).items()))
    config.chmod(0o600)
    script = Path(migration.__file__).resolve()
    def run(*args):
        output = subprocess.check_output([sys.executable, script, '--service', 'fixture', '--namespace', namespace, *args],
                                         env={**os.environ, 'PGSERVICEFILE': str(config)}, text=True)
        return json.loads(output)
    with psycopg.connect(distribution_target_dsn, autocommit=True) as c:
        from psycopg import sql
        owner = namespace + '_distribution_installation' if namespace else 'distribution_installation'
        c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(owner)))
        c.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(owner)))
        if namespace:
            c.execute('CREATE SCHEMA distribution_installation')
            c.execute('CREATE TABLE distribution_installation.feature_initializations(id text, evidence jsonb)')
        c.execute('CREATE TABLE feature_initializations(id text primary key,evidence jsonb)')
        c.execute("INSERT INTO feature_initializations VALUES('ordinary_lineage_events.v2','{}')")
        assert run()['changed']['migrate_installations'] == 1
        assert c.execute('SELECT count(*) FROM feature_initializations').fetchone()[0] == 1
        assert run('--apply')['committed']
        assert c.execute('SELECT request_key FROM instruction_executions').fetchall() == [('ordinary_lineage_events',)]
        assert not any(run('--apply')['changed'].values())
        if namespace:
            assert c.execute("SELECT to_regclass('distribution_installation.feature_initializations')").fetchone()[0]
            assert c.execute("SELECT to_regclass('distribution_installation.instruction_executions')").fetchone()[0] is None


def test_view_conversion_keeps_public_and_column_privileges(distribution_target_dsn):
    from psycopg import sql
    from management_portal.society_service.lineage import release_snapshot
    from scripts.release_snapshot_grants import privileges
    columns = release_snapshot.STRUCTURE_COLUMNS['families']
    with psycopg.connect(distribution_target_dsn, row_factory=dict_row) as c:
        c.execute('CREATE SCHEMA society')
        c.execute('CREATE SCHEMA society_releasing')
        definitions = sql.SQL(', ').join(sql.SQL('{} text').format(sql.Identifier(col)) for col in columns)
        c.execute(sql.SQL('CREATE TABLE society.families ({},auto_migrate boolean,auto_migrate_priority text[])').format(definitions))
        c.execute('CREATE VIEW society_releasing.families WITH (security_invoker=true, security_barrier=true) '
                  'AS SELECT * FROM society.families')
        c.execute('GRANT SELECT ON society_releasing.families TO PUBLIC')
        c.execute('GRANT UPDATE(family_id) ON society_releasing.families TO PUBLIC')
        grants = privileges(c)
        assert migration.migrate_snapshot_views(c) == 3
        assert migration.migrate_snapshot_views(c) == 0
        assert privileges(c) == grants
        assert c.execute("SELECT has_table_privilege('society_releasing.families','SELECT') AS ok").fetchone()['ok']


def test_step_six_preflight_refuses_private_retries_and_unresolved_authors(tmp_path):
    import json
    from scripts.maintenance.context_receipt_cutover import verify_reviews

    review = tmp_path / 'original.json'
    review.write_text(json.dumps({'status': 'submission_failed'}))
    with pytest.raises(ValueError, match='private review'):
        verify_reviews(tmp_path)
    review.write_text(json.dumps({'status': 'blocked'}))
    assert verify_reviews(tmp_path)['private_terminal'] == 1
    bindings = tmp_path / 'package-bindings'
    bindings.mkdir()
    (bindings / 'package.json').write_text('{"ambiguous":true}')
    with pytest.raises(ValueError, match='binding'):
        verify_reviews(tmp_path)


def test_step_six_preflight_checks_reservations_and_inflight_tasks(distribution_target_dsn, monkeypatch):
    from scripts.maintenance import context_receipt_cutover as cutover

    monkeypatch.setattr(cutover, '_database_schema', str)
    with psycopg.connect(distribution_target_dsn, row_factory=dict_row) as c:
        c.execute('CREATE SCHEMA service_invocations')
        c.execute('CREATE TABLE service_invocations.service_invocations(actor text)')
        c.execute('CREATE SCHEMA business_tasks')
        c.execute('CREATE TABLE business_tasks.tasks(kind text, ended_at timestamptz)')
        c.execute("INSERT INTO business_tasks.tasks VALUES('society.service_invocation', NULL)")
        with pytest.raises(ValueError, match='in progress'):
            cutover.verify_reservations(c)
        c.execute('UPDATE business_tasks.tasks SET ended_at=now()')
        cutover.verify_reservations(c)
        c.execute("INSERT INTO service_invocations.service_invocations VALUES('alice')")
        with pytest.raises(ValueError, match='Frozen plan'):
            cutover.verify_reservations(c)
