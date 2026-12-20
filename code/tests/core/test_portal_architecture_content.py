"""Publication checks on text, runtime ownership and monitor observations.

:module: platform.core
"""
from scripts.portal_architecture_content import (crowded_inotify_processes, inspect_text, inotify_watches,
                                                  people_pattern, skill_paths)
from tests.core.test_portal_architecture_audit import fixture, runtime_audit


def test_prompt_findings_are_counts_and_tool_calls_are_valid():
    names = {'ApplyLineageChanges','CreatePost'}
    available = {'society':{'residents'},'agent':{'segments'},'permission':set()}
    def check(text, published=True):
        return inspect_text(text, names=names, tables=available,
                            exists=lambda path: path=='scripts/resident_hatg_instruction.py',
                            published=published, people=people_pattern({'weihao', 'ET', 'dirty-base'}))
    assert not check('在 `permission.requirements` 中返回固定槽。')
    assert check('读取 `permission.requirements` 表。') == {'unknown_table': 1}
    assert not check('用 ApplyLineageChanges、CreatePost，读取 `society.residents` 表。OpenAI。'
                     '使用 scripts/resident_hatg_instruction.py 和 https://github.com/weihao/demo/wiki/Init')
    assert check('CreateWire。表 `society.missing` 和 `family_relays`。使用 scripts/missing.py。') == {
        'unknown_instruction':1,'unknown_table':2,'missing_path':1}
    assert check('执行 /retired/code/scripts/resident_hatg_instruction.py')['missing_client']==1
    assert not check('执行 ${code_root}/scripts/resident_hatg_instruction.py')
    assert check('已于11月7日删除')['dated_prose']==1
    assert check('weihao 2026-11-01',False)=={}
    assert check('weihao 2026-11-01')=={'site_or_person':1,'dated_prose':1}
    assert check('（decision_44cf587c1721，ET 10-06）')=={'site_or_person':1,'dated_prose':1}
    assert check('迁移在 11月7日 完成，2026年11月7日 记录')=={'dated_prose':2}
    assert check('ETag、GET、Dirty-Base 与 OpenRouter、OpenClaw、ResetBell')=={}
    assert check('协议版本 `2025-06-18`，见 https://modelcontextprotocol.io/specification/2026-07-28/server')=={}
    assert check('调用 `agent.steer`。区间 1-10、v1.10-12')=={}


def test_people_come_from_the_site_and_skills_name_their_own_files():
    assert people_pattern(set()) is None
    assert people_pattern({'x', 'hk'}).findall('hk 与 x、hk-1') == ['hk']
    files = {'core_skills/tool/scripts/id.py'}
    paths = skill_paths(files.__contains__, lambda relative: 'core_skills/tool/' + relative in files)
    names = {'ApplyLineageChanges'}
    def count(exists):
        return inspect_text('运行 scripts/id.py', names=names, tables={}, exists=exists, published=True)
    assert count(paths) == {}
    assert count(files.__contains__) == {'missing_path': 1}


def test_inotify_per_pid(tmp_path):
    (tmp_path/'17/fd').mkdir(parents=True)
    (tmp_path/'17/fdinfo').mkdir()
    (tmp_path/'17/fd/8').symlink_to('anon_inode:inotify')
    (tmp_path/'17/fdinfo/8').write_text('flags: 0\ninotify wd:2 ino:1\ninotify wd:1 ino:3\n')
    (tmp_path/'17/fd/9').symlink_to('socket:[1]')
    assert inotify_watches(tmp_path)=={'by_pid':{'17':2},'inaccessible_processes':0}
    (tmp_path/'sys/fs/inotify').mkdir(parents=True)
    (tmp_path/'sys/fs/inotify/max_user_watches').write_text('4\n')
    observation = inotify_watches(tmp_path)
    assert observation['max_user_watches'] == 4 and crowded_inotify_processes(observation) == 0
    assert crowded_inotify_processes({'by_pid': {'1': 3, '2': 1}, 'max_user_watches': 4}) == 1
    assert crowded_inotify_processes({'by_pid': {'1': 3}}) == 0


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
                     ('missing','codex','',false),('implicit','kimi','',true),('facade','','',false),
                     ('blank','codex','  \t',true),('unset','codex',NULL,true)""")
        db.execute("INSERT INTO tasks VALUES ('society.family_input_duty','f','queued')")
        db.execute("INSERT INTO family_residents VALUES ('f','missing','steward'),('other','facade','steward')")
        db.execute("INSERT INTO generations VALUES ('present'),('removed'),('unknown')")
        db.execute("INSERT INTO apps VALUES ('present')")
        db.execute("INSERT INTO removed VALUES ('workbench','removed'),('resident','unknown')")
        assert db.execute(queries['society.residents_missing_route']).fetchone()[0]==3
        db.execute("CREATE TEMP TABLE provider_bindings(binding_id text,provider_session_ref text) ON COMMIT DROP")
        db.execute("""CREATE TEMP TABLE provider_sessions(provider_session_ref text,provider text,
                       backend_route_id text) ON COMMIT DROP""")
        db.execute("CREATE TEMP TABLE registrations(provider text,route_id text) ON COMMIT DROP")
        db.execute("""CREATE TEMP TABLE conversation_input_states(resident_id text,state text,
                      updated_at timestamptz,message_id text) ON COMMIT DROP""")
        db.execute("""CREATE TEMP TABLE resident_execution_work(resident_id text,input_message_id text,
                      execution_id text) ON COMMIT DROP""")
        db.execute("""CREATE TEMP TABLE executions(execution_id text,agent_id text,status text,
                      created_at timestamptz,finished_at timestamptz) ON COMMIT DROP""")
        db.execute("INSERT INTO registrations VALUES ('codex','account'),('kimi','')")
        db.execute("INSERT INTO conversation_input_states VALUES ('blank','running',now()-interval '2 days','msg')")
        db.execute("INSERT INTO provider_bindings VALUES ('resident:missing','ok'),('resident:explicit','dangling')")
        db.execute("INSERT INTO provider_sessions VALUES ('ok','codex','account')")
        assert db.execute(queries['society.residents_pending_route']).fetchone()[0] == 2
        assert db.execute(queries['society.pending_route_with_aged_input']).fetchone()[0] == 1
        aged = queries['society.aged_preparation_without_route']
        assert db.execute(aged).fetchone()[0] == 0
        db.execute("INSERT INTO resident_execution_work VALUES ('blank','msg','exec')")
        db.execute("INSERT INTO executions VALUES ('exec','blank','preparing',now()-interval '2 days',NULL)")
        assert db.execute(aged).fetchone()[0] == 1
        db.execute("UPDATE executions SET status='completed',finished_at=now()")
        assert db.execute(aged).fetchone()[0] == 0
        assert db.execute(queries['society.invalid_native_route']).fetchone()[0] == 1
        db.execute("UPDATE provider_sessions SET backend_route_id=''")
        db.execute("INSERT INTO residents VALUES ('bad','codex','unknown',true)")
        assert db.execute(queries['society.invalid_native_route']).fetchone()[0] == 3
        for key in ('society.closed_stewards_with_duty',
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


def test_project_paths_and_engineering_terms_keep_real_findings(tmp_path):
    project = tmp_path / 'project' / 'scripts'
    project.mkdir(parents=True)
    (project / 'board.py').touch()
    text = (f'{project}/board.py {project}/absent.py scripts/stale.py '
            'OpenPI OpenHands OpenGL OpenUSD CommitLimit CreateMissing '
            'Liberty `setup/hold` 表，数据表 `missing_relation`')
    result = inspect_text(text, names={'OpenThing', 'CommitThing'}, tables={}, published=False,
                          project_root=tmp_path, exists=lambda path: path == 'scripts/absent.py')
    assert result == {'missing_path': 2, 'unknown_instruction': 1, 'unknown_table': 1}


def test_nested_skill_uses_its_own_package(tmp_path):
    from scripts.portal_architecture_content import skill_folder
    package = tmp_path / 'vendor' / 'sample'
    docs = package / 'docs'
    docs.mkdir(parents=True)
    (package / 'SKILL.md').touch()
    assert skill_folder(docs / 'guide.md', tmp_path) == package


def test_resident_relative_paths_follow_its_declared_checkout(tmp_path):
    from scripts.portal_architecture_content import resident_paths
    projects = tmp_path / 'projects'
    project = projects / 'research'
    resident = project / 'agents' / 'lineage' / 'residents' / 'resident'
    checkout = project / 'worktree'
    other = projects / 'other'
    for root in (checkout, other, project / 'main'):
        (root / '.git').mkdir(parents=True)
        (root / 'scripts').mkdir()
    (checkout / 'scripts' / 'run.py').touch()
    (other / 'scripts' / 'private.py').touch()
    (checkout / 'scripts' / 'escaped.py').symlink_to(other / 'scripts' / 'private.py')
    note = f'- worktree：`{checkout}`\nOther branch: `{project / "main"}`.'
    exists = lambda path: path == 'scripts/portal.py'
    resolves = resident_paths(exists, note, resident, projects)
    assert resolves('scripts/portal.py') and resolves('scripts/run.py')
    assert not resolves('scripts/escaped.py') and not resolves('scripts/missing.py')
    assert not resident_paths(exists, f'`{other}`', resident, projects)('scripts/private.py')
    assert not resident_paths(exists, f'`{checkout}` or `{project / "main"}`', resident, projects)('scripts/run.py')


def test_directory_review_requires_current_identity_and_path(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from management_common.portal.database import portal_database
    from scripts import portal_architecture_content as content
    root = tmp_path / 'projects'
    bound = root / 'p/agents/lineage_old/checkout'
    bound.mkdir(parents=True)
    entry = {'folder': 'p/agents/lineage_old', 'binding': 'p/agents/lineage_old/checkout',
             'resource_id': 'workspace_reviewed'}
    (tmp_path / 'architecture-folder-reviews.json').write_text(json.dumps({'instance_id': 'test', 'reviews': [entry]}))
    instance = SimpleNamespace(root=tmp_path, instance_id='test', area=lambda _: root)
    monkeypatch.setattr(content, '_database_schema', lambda _: 'pg_temp')
    with portal_database(schema='society').transaction() as db:
        db.execute('CREATE TEMP TABLE workspaces(workspace_id text, path text)')
        db.execute('INSERT INTO workspaces VALUES (%s,%s)', ('workspace_other', 'projects:' + entry['binding']))
        assert content.reviewed_folder_paths(instance, db) == set()
        db.execute('UPDATE workspaces SET workspace_id=%s', (entry['resource_id'],))
        assert content.reviewed_folder_paths(instance, db) == {bound.parent}
        db.execute('UPDATE workspaces SET path=%s', ('projects:p/another',))
        assert content.reviewed_folder_paths(instance, db) == set()
