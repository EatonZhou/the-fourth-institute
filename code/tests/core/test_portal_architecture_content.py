"""Publication checks on text, runtime ownership and monitor observations.

:module: platform.core
"""
from scripts.portal_architecture_content import inspect_text, inotify_watches
from tests.core.test_portal_architecture_audit import fixture, runtime_audit


def test_prompt_findings_are_counts_and_tool_calls_are_valid():
    names = {'ApplyLineageChanges','CreatePost'}
    available = {'society':{'residents'},'agent':{'segments'}}
    def check(text, published=True):
        return inspect_text(text, names=names, tables=available,
                            exists=lambda path: path=='scripts/resident_hatg_instruction.py',
                            published=published)
    assert not check('用 ApplyLineageChanges、CreatePost，读取 `society.residents` 表。OpenAI。'
                     '使用 scripts/resident_hatg_instruction.py 和 https://github.com/weihao/demo/wiki/Init')
    assert check('CreateWire。表 `society.missing` 和 `family_relays`。使用 scripts/missing.py。') == {
        'unknown_instruction':1,'unknown_table':2,'missing_path':1}
    assert check('执行 /retired/code/scripts/resident_hatg_instruction.py')['missing_client']==1
    assert not check('执行 ${code_root}/scripts/resident_hatg_instruction.py')
    assert check('已于11月7日删除')['dated_prose']==1
    assert check('weihao 2026-11-01',False)=={}
    assert check('weihao 2026-11-01')=={'site_or_person':1,'dated_prose':1}


def test_inotify_per_pid(tmp_path):
    (tmp_path/'17/fd').mkdir(parents=True)
    (tmp_path/'17/fdinfo').mkdir()
    (tmp_path/'17/fd/8').symlink_to('anon_inode:inotify')
    (tmp_path/'17/fdinfo/8').write_text('flags: 0\ninotify wd:2 ino:1\ninotify wd:1 ino:3\n')
    (tmp_path/'17/fd/9').symlink_to('socket:[1]')
    assert inotify_watches(tmp_path)=={'by_pid':{'17':2},'inaccessible_processes':0}


def test_module_entry_file(tmp_path):
    repo, mapping, docs = fixture(tmp_path)
    mapping['modules'][0]['entrypoints']=['src/owned.py','src/missing.py']
    report=runtime_audit(repo,mapping,docs)
    assert [r['path'] for r in report['findings'] if r['code']=='module.entrypoint_missing']==['src/missing.py']


def test_frozen_prefix_counts_only_its_selected_range():
    from management_common.portal.database import portal_database
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from scripts.check_portal_architecture import observe_segment_ownership
    store = AgentDataStore()
    held = store.put_segment(segment_type='input', content='held only by a fork')
    outside = store.put_segment(segment_type='input', content='outside the frozen range')
    store.append_agent_segments('source',[held,outside],actor_ref='test')
    store.fork_agent(source_agent_id='source',target_agent_id='fork',segment_ids=[held],actor_ref='test')
    # Keep the physical Sequence while dropping its Agent claim.
    with portal_database(schema='agent').transaction() as db:
        db.execute("DELETE FROM agents WHERE agent_id='source'")
    assert observe_segment_ownership()['unowned_segments']==1


def test_runtime_counts_follow_declared_route_and_deleted_identity(monkeypatch):
    from management_common.portal.database import portal_database
    from management_common.state import deletions
    from scripts import portal_architecture_database as metrics
    monkeypatch.setattr(metrics, '_database_schema', lambda name: 'pg_temp')
    monkeypatch.setattr(metrics, 'task_table', lambda: 'pg_temp.tasks')
    monkeypatch.setattr(deletions, 'table', lambda: 'pg_temp.removed')
    queries = metrics.work_queries()
    with portal_database(schema='society').transaction() as db:
        for table, fields in {
            'residents':'resident_id text, backend text, backend_route_id text, intake_open bool',
            'tasks':'kind text, subject text, state text',
            'family_residents':'family_id text, resident_id text, role text',
            'generations':'workbench_id text', 'apps':'id text',
            'removed':'kind text, resource_id text'
        }.items():
            db.execute(f'CREATE TEMP TABLE {table} ({fields}) ON COMMIT DROP')
        db.execute("""INSERT INTO residents VALUES ('explicit','codex','account',true),
                     ('missing','codex','',false),('implicit','kimi','',true),('facade','','',false)""")
        db.execute("INSERT INTO tasks VALUES ('society.family_input_duty','f','queued')")
        db.execute("INSERT INTO family_residents VALUES ('f','missing','steward'),('other','facade','steward')")
        db.execute("INSERT INTO generations VALUES ('present'),('removed'),('unknown')")
        db.execute("INSERT INTO apps VALUES ('present')")
        db.execute("INSERT INTO removed VALUES ('workbench','removed'),('resident','unknown')")
        for key in ('society.residents_missing_route','society.closed_stewards_with_duty',
                    'workbenches.generation_target_unknown'):
            assert db.execute(queries[key]).fetchone()[0]==1


def test_scanner_wait_begins_at_due_time(monkeypatch):
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_database as metrics
    monkeypatch.setattr(metrics,'_database_schema',lambda name:'pg_temp')
    monkeypatch.setattr(metrics,'task_table',lambda:'pg_temp.tasks')
    monkeypatch.setattr(metrics, 'schema_name', lambda: 'pg_temp')
    query=metrics.followup_queries()['business_tasks.scanners']
    with portal_database(schema='society').transaction() as db:
        db.execute('CREATE TEMP TABLE scanner(owner_service text,lease_until timestamptz) ON COMMIT DROP')
        db.execute('''CREATE TEMP TABLE tasks(owner_service text,state text,next_attempt_at timestamptz,
                   lease_until timestamptz,created_at timestamptz) ON COMMIT DROP''')
        db.execute("""INSERT INTO tasks VALUES
                   ('SocietyService','queued',now()+interval '31 days',NULL,now()-interval '31 days'),
                   ('SocietyService','queued',now()-interval '30 seconds',NULL,now()-interval '10 days')""")
        result = db.execute(query).fetchone()[0]
        assert next(row for row in result if row['owner_service']=='SocietyService')['oldest_wait_seconds']==30
