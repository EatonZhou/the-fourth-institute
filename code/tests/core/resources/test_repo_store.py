"""Repo storage and Project references through real PostgreSQL owners."""
from tests.support.repo_case import repo_case_path  # noqa: F401 - disposable tmp_path
import copy
import pytest
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources import repo_store,project_rename,resource_identity_backend as backend
from tests.support.directory_fixture_support import directory_owners
from tests.support.project_rename_test_support import world,_Residents
from tests.support.permission_test_support import permissions
from tests.support.resource_identity_backend_test_support import _make_repo

RID='repo_abcdef012345'


def row():
    with get_registry_store().database.readonly_snapshot() as c:
        return dict(c.execute('SELECT *,xmin::text AS xmin FROM repo_records WHERE document_id=%s',(RID,)).fetchone())


def test_repo_shapes_opaque_noop_and_transaction(directory_owners):
    s=get_registry_store()
    original={'id':RID,'project_ids':['Old',None,{'future':'Old'}], 'future':{'token':'Old'},'checkouts':[]}
    with s.writer('repo') as w:w.put('repo',RID,original)
    before=row()
    with s.writer('repo') as w:w.put('repo',RID,copy.deepcopy(original))
    assert row()==before
    with pytest.raises(RuntimeError):
        with s.writer('repo') as w:w.delete('repo',RID);raise RuntimeError()
    assert row()==before
    with s.database.transaction() as c:
        assert repo_store.rename_project(c,'Old','New',apply=False)==[RID]
        assert row()==before
        assert repo_store.rename_project(c,'Old','New',apply=True)==[RID]
    after=row();assert after['project_ids']==['New',None,{'future':'Old'}]
    assert after['document_json']['future']==original['future']
    for value in ({},None,'Old'):
        with s.writer('repo') as w:w.put('repo',RID,{'project_ids':value,'future':'Old'})
        before=row()
        with s.database.transaction() as c:assert repo_store.rename_project(c,'Old','New',apply=True)==[]
        assert before==row()


def test_formal_project_rename_enlists_repo_and_preserves_opaque(world,directory_owners):
    s=get_registry_store();path=world['old_root']/'wt'
    document={'id':RID,'project_ids':['Old','OldX'],'name':'Old','description':'Old',
        'ssh_key':'Old','checkouts':[{'path':str(path),'owner_id':RID}], 'canonical_checkout':str(path),
        'future':{'project_ids':['Old'],'literal':str(path)}}
    with s.writer('repo') as w:w.put('repo',RID,document)
    result=project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    current=s.get('repo',RID)
    assert current['project_ids']==['New','OldX']
    assert current['canonical_checkout']==str(world['new_root']/'wt')
    for key in ('name','description','ssh_key','future'):assert current[key]==document[key]
    assert row()['project_ids']==['New','OldX']
    assert result['database']['tables']['resource_registry.repo_records']==1


def test_formal_project_rename_rolls_back_repo(world,directory_owners,monkeypatch):
    s=get_registry_store()
    with s.writer('repo') as w:w.put('repo',RID,{'id':RID,'project_ids':['Old'],'checkouts':[]})
    before=row()
    monkeypatch.setattr(project_rename.permission_system,'rename_element',lambda *a,**k:(_ for _ in ()).throw(RuntimeError('owner failure')))
    with pytest.raises(RuntimeError,match='owner failure'):
        project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    assert row()==before and world['old_root'].exists() and not world['new_root'].exists()


def test_exported_tree_disappears_before_registration_lock(tmp_path, directory_owners, monkeypatch):
    """清理在登记取得路径锁前完成时，不写入悬空 Repo。"""
    from management_common.directory.cleanup_store import DirectoryCleanupStore

    path = tmp_path / "removed-export"
    path.mkdir()
    original = DirectoryCleanupStore.assert_available
    def after_cleanup(self, target, **kwargs):
        if str(target) == str(path) and path.exists():
            path.rmdir()
        return original(self, target, **kwargs)
    monkeypatch.setattr(DirectoryCleanupStore, "assert_available", after_cleanup)
    with pytest.raises(FileNotFoundError, match="Repo directory not found"):
        backend.register_exported_tree(path)
    assert not any(r["canonical_checkout"] == str(path) for r in backend.load_repo_records())


def test_repo_rescan_preserves_unknown_producer_fields(tmp_path,directory_owners):
    path=tmp_path/'repo';_make_repo(path,'https://example.invalid/repo.git')
    record=backend.register_repo_checkout(path);s=get_registry_store()
    with s.writer('repo') as w:
        value=w.get('repo',record['id']);value['future_producer']={'state':'undetermined','credential_handle':'opaque'};w.put('repo',record['id'],value)
    backend.scan_and_sync_repo_registry([tmp_path],apply=True)
    assert backend.get_repo_record(record['id'])['future_producer']==value['future_producer']


def test_directory_reinitialization_cannot_replace_repo_read_authority(directory_owners):
    from management_portal.resources import content_directories
    from management_portal.resources.registry_store import RegistryStore
    s=get_registry_store()
    with s.writer('repo','paper','knowledge') as w:
        w.put('repo',RID,{'id':RID,'project_ids':['A'],'checkouts':[]})
        w.put('paper','p',{'id':'p','directories':[]})
        w.put('knowledge','k',{})
    before=s.readonly_snapshots('repo','paper','knowledge')
    with s.database.transaction() as c:content_directories.initialize(c,s.database.schema)
    assert s.readonly_snapshots('repo','paper','knowledge')==before
    RegistryStore().install()
    assert s.readonly_snapshots('repo','paper','knowledge')==before
    import psycopg
    with pytest.raises(psycopg.errors.RaiseException,match='Directory dependency writer'):
        with s.database.transaction() as c:
            c.execute("SELECT set_config('tfi.directory_dependency_writer','',true)")
            c.execute("UPDATE repo_records SET document_json=document_json || %s::jsonb WHERE document_id=%s",('{"name":"unowned"}',RID))
    assert s.readonly_snapshots('repo','paper','knowledge')==before


def test_optional_seed_selection_follows_typed_repo_projects():
    import json
    from scripts import tfi_seed_selection as selection
    def insert(identity,projects):
        doc=json.dumps({'id':identity,'project_ids':projects,'canonical_checkout':'projects:'+projects[0]+'/repo'})
        return f'''INSERT INTO "resource_registry"."repo_records" ("collection","document_id","revision","document_json") VALUES ('repo','{identity}',1,'{doc}'::jsonb);'''
    text=insert('repo_removed',[selection.LENIA_PROJECT])+'\n'+insert('repo_kept',['Keep'])
    result,removed,paths=selection.selection(text,{'files':{'projects':'data/projects'}})
    assert 'repo_removed' in removed and 'repo_removed' not in result
    assert 'repo_kept' in result and 'repo_kept' not in removed
    assert 'data/projects/'+selection.LENIA_PROJECT+'/repo' in paths
