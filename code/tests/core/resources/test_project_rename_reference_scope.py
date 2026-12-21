"""Finite Project reference contracts against isolated PostgreSQL.

:module: workflow.project
:design: decision_4648f7fa3295
"""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from management_common.portal.database import portal_database
from management_portal import permission_system
from management_portal.society_service.directory_relocation import rewrite_project_database
from management_portal.resources import project_rename, project_registry
from management_portal.resources.registry_store import get_registry_store, collection_tables
from tests.support.permission_test_support import permissions  # noqa: F401
from tests.support.project_rename_test_support import world, _Residents  # noqa: F401


def rename(world):
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    return rewrite_project_database(change, apply=True)


def registry_rows():
    with portal_database(schema='resource_registry').snapshot() as c:
        tables=set(collection_tables().values())
        rows=[tuple(row) for table in sorted(tables) for row in c.execute(
            f'SELECT collection,document_id,document_json,xmin::text FROM {table}').fetchall()]
        return sorted(rows,key=lambda row:row[:2])


def test_real_registry_fields_and_opaque_tool_remain_distinct(world):
    registry = get_registry_store()
    record = {'id': 'article_eeeeeeeeeeee', 'title': 'Old', 'project_ids': ['Old', 'OldX'],
              'config': {'project_ids': ['Old'], 'Old': 'Old'}, 'description': 'Old', 'roots': []}
    with registry.writer('article','repo','article_restorations') as w:
        w.put('article', record['id'], record)
        w.put('repo','repo_eeeeeeeeeeee', {**record, 'id':'repo_eeeeeeeeeeee', 'checkouts':[]})
        w.put('article','article_ffffffffffff', {**record, 'id':'article_ffffffffffff', 'project_ids':['OldX']})
        w.put('article_restorations','Old', record)
    from management_portal.resources.tool_storage import get_tool_store
    tools = get_tool_store()
    tool = {'resource_id':'tool_eeeeeeeeeeee','resource_type':'tool','name':'Old','version':1,
            'description':'Old','mount':{'type':'ssh','host':'Old','command':'project:Old'}, 'code':'Old'}
    with tools.writer('tool') as w:
        w.put('tool',tool['resource_id'],tool)
    before = registry_rows()
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    preview = rewrite_project_database(change, apply=False)
    assert registry_rows() == before
    result = rename(world)
    assert preview.registry == result.registry
    assert preview.tables == result.tables
    for collection, rid in [('article',record['id']),('repo','repo_eeeeeeeeeeee')]:
        after=registry.get(collection,rid)
        assert after['project_ids'] == ['New','OldX']
        assert after['title'] == after['description'] == 'Old'
        assert after['config'] == record['config']
    assert tools.get('tool',tool['resource_id']) == tool
    stable = lambda rows: [r for r in rows if r[:2] in [('article','article_ffffffffffff'),('article_restorations','Old')]]
    assert stable(registry_rows()) == stable(before)  # includes xmin
    assert result.tables['resource_registry.article_registration_records'] == 1
    assert result.tables['resource_registry.project_registration_records'] == 1
    assert result.tables['resource_registry.repo_records'] == 1
    change = project_rename.ProjectRename('New', 'Old', world['old_root'], world['old_root'])
    rewrite_project_database(change, apply=True)
    assert registry.get('article', record['id']) == record
    assert tools.get('tool',tool['resource_id']) == tool
    assert stable(registry_rows()) == stable(before)


def test_rename_without_article_registry_owner(world, monkeypatch):
    from management_portal.resources import registry_store

    owners = [(feature, owner) for feature, owner in registry_store.feature_registry_owners()
              if 'article' not in owner['tables']]
    monkeypatch.setattr(registry_store, 'feature_registry_owners', lambda: owners)
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    preview = rewrite_project_database(change, apply=False)
    assert 'article' not in preview.registry
    assert preview.registry[project_registry.COLLECTION] == {project_registry.DOCUMENT_ID}
    assert rename(world).tables == preview.tables


def test_workbench_current_and_published_relations_leave_version_content_and_archive(world):
    from management_portal.workbench.store import Store
    store = Store()
    store.install()
    def snapshot():
        with store.database.snapshot() as c:
            return {r['revision']: (r['project_ids'], r['content'], r['xmin'])
                    for r in c.execute("""SELECT revision,project_ids,to_jsonb(v)-'project_ids' AS content,
                        xmin::text AS xmin FROM versions v WHERE app_id='app-e2'""")}

    with store.database.transaction() as c:
        c.execute("""INSERT INTO apps(id,actor,builtin,revision,published,created_at,updated_at,navigation)
                     VALUES ('app-e2','alice','e2',3,1,now(),now(),'menu')""")
        for rev, ids in [(1, ['OA', 'Old', 'OldX']), (2, ['Old']), (3, ['New', 'Old', 'OldX'])]:
            c.execute("""INSERT INTO versions(app_id,revision,title,description,html,path,updated_at,project_ids)
                         VALUES ('app-e2',%s,'Old','Old','Old','',now(),%s)""", (rev, ids))
    before = snapshot()
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    preview = rewrite_project_database(change, apply=False)
    assert preview.tables['workbenches.versions'] == 2
    assert snapshot() == before
    assert rename(world).tables == preview.tables
    after = snapshot()
    assert after[1][0] == ['New', 'OA', 'OldX']
    assert after[3][0] == ['New', 'OldX']
    assert after[2] == before[2]  # Even the archived row's xmin stays unchanged.
    assert {rev: row[1] for rev, row in after.items()} == {rev: row[1] for rev, row in before.items()}


def test_permission_owner_preserves_principals_evidence_and_unrelated_scheme(world):
    store = world['permissions'].store
    sid = store.scheme_id
    with portal_database(schema='permission').transaction() as c:
        c.execute("INSERT INTO scheme_nodes VALUES ('e2-unrelated','P','Old','@users','user',ARRAY['@users','Old'])")
        c.execute("INSERT INTO scheme_entries(scheme_id,entry_id,effect,p_node,a_node,r_node,issued_by) VALUES ('e2-unrelated','Old','permit','Old','Old','Old','Old')")
        c.execute("INSERT INTO scheme_objects VALUES (%s,'e2-members',%s::jsonb)",(sid,json.dumps([['members','Old','Old']])))
        c.execute("INSERT INTO prepared_task_credentials(issuer,recipient,message_id,a_node,r_node,scheme_id,credential_id,state) VALUES ('Old','Old','Old','@viewer','Old',%s,'e2-credential','pending')",(sid,))
        c.execute("INSERT INTO user_authorizations(resident_id,message_id,a_node,r_node,authorization_id,scheme_id,credential_id,issuer,source_digest,evidence,source_resident_id,bound_input_message_id,execution_id) VALUES ('Old','Old','@viewer','Old','e2-auth',%s,'e2-credential','Old','Old','Old','Old','Old','Old')",(sid,))
        untouched = [tuple(r) for r in c.execute("SELECT *,xmin::text FROM scheme_entries WHERE scheme_id='e2-unrelated'")]
    rename(world)
    with portal_database(schema='permission').snapshot() as c:
        assert [tuple(r) for r in c.execute("SELECT *,xmin::text FROM scheme_entries WHERE scheme_id='e2-unrelated'")] == untouched
        row=c.execute("SELECT relations FROM scheme_objects WHERE scheme_id=%s AND object_id='e2-members'",(sid,)).fetchone()
        assert row[0] == [['members','New','New']]
        assert tuple(c.execute("SELECT issuer,recipient,message_id,r_node,state FROM prepared_task_credentials WHERE credential_id='e2-credential'").fetchone()) == ('Old','Old','Old','New','pending')
        assert tuple(c.execute("SELECT resident_id,message_id,r_node,issuer,source_digest,evidence FROM user_authorizations WHERE authorization_id='e2-auth'").fetchone()) == ('Old','Old','New','Old','Old','Old')
    assert world['permissions'].holds('alice','@admin','New')
    # Re-syncing the new project must not duplicate the saved object's old identity.
    from management_portal.permission_system.facts import Fact
    world['permissions'].place(Fact('project','New'))
    with store.read() as c:
        objects=store.objects(c,['Old','New'])
        assert set(objects)=={'New'}


# The whole-registry snapshot must exclude unrelated asynchronous index writers.
@pytest.mark.isolated_storage_shape
def test_late_failure_rolls_back_registry_permission_and_directory(world, monkeypatch):
    from management_portal.resources import get_resource_service

    # Finish initial directory registrations before taking the whole-registry snapshot.
    assert get_resource_service()._index().wait_for_refresh(), 'initial resource indexing did not finish'
    from management_portal.resources.workspace.store import WorkspaceStore
    store = WorkspaceStore()
    wid = 'workspace_eeeeeeeeeeee'
    store.ensure(wid, str(world['old_root'] / 'owned'), owner_id='Old', title='Old')
    original_workspace = store.rows([wid])[wid]
    before=registry_rows()
    original=permission_system.rename_element
    def fail(*args,**kwargs):
        original(*args,**kwargs)
        if kwargs['apply']:
            raise RuntimeError('e2-after-permission')
    monkeypatch.setattr(permission_system,'rename_element',fail)
    with pytest.raises(RuntimeError,match='e2-after-permission'):
        project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    assert registry_rows()==before
    assert store.rows([wid])[wid] == original_workspace
    assert dependency_owner(wid) == 'Old'
    assert (world['old_root'] / 'summary.md').read_text() == "# Old\n\n目标\n"
    assert world['old_root'].exists() and not world['new_root'].exists()
    assert world['permissions'].holds('alice','@admin','Old')
    assert world['permissions'].store.paths('R',['Old','New']).keys()=={'Old'}


def test_concurrent_registry_writer_is_read_after_its_commit(world):
    registry=get_registry_store()
    held,release,renaming=Event(),Event(),Event()
    def ordinary_write():
        with registry.writer(project_registry.COLLECTION) as w:
            document=w.get(project_registry.COLLECTION,project_registry.DOCUMENT_ID)
            document['projects'][0]['description']='concurrent edit retained'
            w.put(project_registry.COLLECTION,project_registry.DOCUMENT_ID,document)
            held.set()
            assert release.wait(10)
    def move():
        renaming.set()
        return rename(world)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer=pool.submit(ordinary_write)
        assert held.wait(10)
        pending=pool.submit(move)
        assert renaming.wait(10)
        # A second connection observes the rename waiting on the real collection
        # advisory lock, not a mock or an assumed sleep-based overlap.
        import time
        with registry.database.read() as c:
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                if c.execute("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted").fetchone()[0]:
                    break
                time.sleep(.01)
            else:
                pytest.fail('rename never waited for the writer')
        release.set()
        writer.result(10)
        pending.result(10)
    doc=registry.get(project_registry.COLLECTION,project_registry.DOCUMENT_ID)
    assert doc['projects'][0]['id']=='New'
    assert doc['projects'][0]['description']=='concurrent edit retained'


def dependency_owner(wid):
    with portal_database(schema='directory_lifecycle').snapshot() as connection:
        return connection.execute(
            "SELECT owner_id FROM directory_dependencies WHERE kind='workspace' AND object_id=%s", (wid,)
        ).fetchone()[0]


def test_registered_rename_owners_share_connection_and_lock_order(world, monkeypatch):
    """预演与写入按同一锁顺序各调用一次已登记的属主。"""
    contributions = project_rename.contributions
    calls = {False: [], True: []}

    def observe(key, owner):
        def run(connection, old_id, new_id, *, apply):
            calls[apply].append((key, connection))
            return owner(connection, old_id, new_id, apply=apply)
        return run

    def traced(hook):
        owners = contributions(hook)
        if hook != "project.rename_transaction":
            return owners
        return tuple((key, observe(key, owner)) for key, owner in owners)

    monkeypatch.setattr(project_rename, "contributions", traced)
    change = project_rename.ProjectRename("Old", "New", world["old_root"], world["old_root"])
    for apply in (False, True):
        rewrite_project_database(change, apply=apply)
        participants = {"workspace", "wall", "workbench"}
        assert [key for key, _ in calls[apply] if key in participants] == ["workspace", "wall", "workbench"]
        assert all(connection is calls[apply][0][1] for _, connection in calls[apply])


def test_project_owned_workspace_changes_only_its_current_owner(world):
    from management_portal.resources.workspace.store import WorkspaceStore
    store=WorkspaceStore()
    wid='workspace_eeeeeeeeeeee'
    store.ensure(wid,str(world['old_root']/'owned'),owner_id='Old',title='Old')
    before=store.rows([wid])[wid]
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    preview = rewrite_project_database(change, apply=False)
    assert preview.tables['workspace.workspaces'] == 1
    assert store.rows([wid])[wid] == before and dependency_owner(wid) == 'Old'
    assert rename(world).tables == preview.tables
    assert dependency_owner(wid) == 'New'
    after=store.rows([wid])[wid]
    assert after['owner_id']=='New'
    assert after['title']=='Old' and after['path']==before['path']
    assert after['updated_at']>before['updated_at']


def test_wall_access_binding_is_not_its_board_id_title_or_automation(world):
    from management_portal.features.wall.store import database
    db=database()
    db.install()
    with db.transaction('wall') as c:
        c.execute("INSERT INTO wall_projects(id,title,root,project_id,automation,schedules,deleting) VALUES ('Old','Old','/outside/Old','Old',%s::jsonb,'{}',FALSE)",
                  (json.dumps({'message':'Old','project_id':'Old'}),))
    change = project_rename.ProjectRename('Old', 'New', world['old_root'], world['old_root'])
    preview = rewrite_project_database(change, apply=False)
    assert preview.tables['portal_wall.wall_projects'] == 1
    assert rename(world).tables == preview.tables
    with db.read() as c:
        row=c.execute("SELECT id,title,root,project_id,automation FROM wall_projects WHERE id='Old'").fetchone()
        assert tuple(row)==('Old','Old','/outside/Old','New',{'message':'Old','project_id':'Old'})
