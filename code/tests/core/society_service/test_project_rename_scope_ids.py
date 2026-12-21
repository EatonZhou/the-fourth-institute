"""Typed Project scopes follow RenameProject, unlike same-named user scopes.

:module: workflow.project
:design: decision_4648f7fa3295
"""
from tests.support import society_publication_test_support as pub
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
import pytest

from management_common.portal.database import portal_database
from management_portal.society_service.resident import workspace_registration
from management_portal.resources import project_rename
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.society_service import principal_hierarchy as hierarchy, resource_client
from management_portal.society_service.business_fact_views import read_records
from management_portal.society_service.directory_relocation import rewrite_project_database
from tests.core.society_service.test_project_rename_deleted_contract import identities, ACTIVE, DELETED, LINEAGE
from tests.support.permission_test_support import permissions  # noqa: F401
from tests.support.project_rename_test_support import world, _Residents  # noqa: F401

MEMBER='resident_555555555555'
LEADER='resident_666666666666'
USER='resident_888888888888'
UNKNOWN='resident_aaaaaaaaaaaa'
CHILD='lineage_777777777777'
PERSONAL='lineage_999999999999'
WORKSPACE_PATHS=workspace_registration.registered_paths


def rows(store):
    with store.database.snapshot() as c:
        return {r['resident_id']:tuple(r) for r in c.execute(
            'SELECT resident_id,principal_hierarchy_json,updated_at,title,description,xmin::text FROM residents ORDER BY resident_id')}


@pytest.fixture
def scopes(identities, monkeypatch):
    world,store,_=identities
    monkeypatch.setattr(workspace_registration,'registered_paths',WORKSPACE_PATHS)
    from management_portal.resources.workspace.store import WorkspaceStore
    workspaces=WorkspaceStore()
    for rid in (MEMBER,LEADER,USER,UNKNOWN):
        workspaces.ensure(rid.replace('resident_','workspace_'),str(world['projects'].parent/'scopes'/rid))
    homes={LINEAGE:{'lineage_id':LINEAGE,'project_id':'Old','leader_resident_id':ACTIVE,'principal_hierarchy':{'level':'project','scope_id':'Old'}},
           CHILD:{'lineage_id':CHILD,'project_id':'Old','leader_resident_id':LEADER,'principal_hierarchy':{'level':'lineage','scope_id':'Old'}},
           PERSONAL:{'lineage_id':PERSONAL,'project_id':'','leader_resident_id':USER,'lineage_membership':'personal','principal_hierarchy':{'level':'user','scope_id':'Old'}}}
    with store.database.transaction() as c:
        workspaces.cleanup.lock(c)
        from management_portal.society_service.directory_owner import record_resident_directory,record_lineage_directory
        from management_common.directory.dependencies import prepare_write
        prepare_write(c)
        for lid,owner,project,personal in [(CHILD,LEADER,'Old',False),(PERSONAL,USER,'',True)]:
            c.execute('INSERT INTO lineages(lineage_id,title,project_id,leader_resident_id,lineage_membership,revision,layout_revision,created_by) VALUES (%s,%s,%s,%s,%s,1,1,%s)',
                      (lid,'Old',project,owner,'personal' if personal else 'project','sample_admin'))
        for rid,lid in [(MEMBER,LINEAGE),(LEADER,CHILD),(USER,PERSONAL),(UNKNOWN,LINEAGE)]:
            c.execute("INSERT INTO residents(resident_id,title,backend,owned_workspace_id) VALUES (%s,'Old','codex',%s)",(rid,rid.replace('resident_','workspace_')))
            c.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident')",(rid,lid))
            record_resident_directory(c,rid,lid)
        for lid,project in [(CHILD,'Old'),(PERSONAL,'')]:
            record_lineage_directory(c,lid,project)
        for rid,lid in [(ACTIVE,LINEAGE),(MEMBER,LINEAGE),(LEADER,CHILD),(USER,PERSONAL)]:
            # Same generator and home.project_id evidence as save_resident_record;
            # personal registration supplies the owner username instead.
            value=hierarchy.classify_existing({'resident_id':rid},homes[lid],evidence={
                'scope_ids':['Old'],'category':'personal_ama' if rid==USER else ''})
            c.execute("UPDATE residents SET principal_hierarchy_json=%s::jsonb,backend=%s,updated_at=clock_timestamp(),directory_json=jsonb_build_object('owner_id',resident_id) WHERE resident_id=%s",
                      (json.dumps(value),'codex',rid))
        for rid,value in [(DELETED,{'level':'project','category':'project_leader','scope_ids':['Old']}),
                          (UNKNOWN,{'level':'resident','category':'future_scope','scope_ids':['Old']})]:
            c.execute('UPDATE residents SET principal_hierarchy_json=%s::jsonb WHERE resident_id=%s',(json.dumps(value),rid))
        for rid,lid in [(ACTIVE,LINEAGE),(MEMBER,LINEAGE),(LEADER,CHILD),(USER,PERSONAL)]:
            record_resident_directory(c,rid,lid)
    canonical=read_records([ACTIVE,MEMBER,LEADER,USER,UNKNOWN])
    store.enqueue_resident_resource_projection(ACTIVE,canonical[ACTIVE])
    registry=get_registry_store()
    with registry.writer('resident','domain_live_sources') as writer:
        for rid,current in canonical.items():
            descriptor=resource_client._resident_resource_projection(current)['descriptor']
            writer.put('resident',rid,descriptor)
            writer.put('domain_live_sources',rid,descriptor)
    return world,store


def test_scope_writers_follow_typed_projects_and_read_back_through_cached_projection(scopes):
    world,store=scopes
    before=rows(store)
    reader=CollaborationDescriptorStore()
    indexed=[{'resource_id':r,'resource_type':'resident'} for r in (ACTIVE,MEMBER,LEADER,USER,UNKNOWN)]
    reader.attributes_for_records(indexed)
    change=project_rename.plan('Old','New')
    preview=rewrite_project_database(change,apply=False)
    assert rows(store)==before
    project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    canonical=read_records([ACTIVE,MEMBER,LEADER,USER,UNKNOWN])
    cached=reader.attributes_for_records(indexed)
    for rid in (ACTIVE,MEMBER,LEADER):
        assert canonical[rid]['principal_hierarchy']['scope_ids']==['New']
        assert cached[rid]['principal_hierarchy']['scope_ids']==['New']
        assert cached[rid]['project_ids']==['New']
        assert canonical[rid]['title']=='Old'
        # Future fallback generation reads the renamed home rather than storing
        # the original Project ID again.
        home=store.lineage_definition(canonical[rid]['lineage_id'])
        generated=hierarchy.classify_existing({'resident_id':rid},home,evidence={'scope_ids':[home['project_id']]})
        assert generated['scope_ids']==['New']
    assert DELETED not in before and DELETED not in rows(store)
    for rid in (USER,UNKNOWN):
        assert rows(store)[rid]==before[rid]  # includes xmin and updated_at
    assert canonical[USER]['principal_hierarchy']=={'level':'user','category':'personal_ama','scope_ids':['Old']}
    assert cached[USER]['principal_hierarchy']['scope_ids']==['Old']
    assert get_registry_store().get('domain_live_sources',ACTIVE)['attributes']['principal_hierarchy']['scope_ids']==['Old']
    assert preview.tables['society.residents']==3
    with store.database.snapshot() as c:
        queued=c.execute(f"SELECT payload->'record' AS payload_json,(payload->>'revision')::bigint AS revision FROM {pub.tasks.table()} WHERE kind='{pub.tasks.PROJECTION}' AND subject=%s ORDER BY created_at DESC LIMIT 1",(ACTIVE,)).fetchone()
        assert queued['payload_json']['principal_hierarchy']['scope_ids']==['New']
        assert queued['payload_json']['project_id']=='New' and queued['revision']>1


def test_scope_update_rolls_back_with_project_transaction(scopes,monkeypatch):
    world,store=scopes
    before=rows(store)
    def fail(*args,**kwargs):
        raise RuntimeError('after-scope-owner')
    owners = project_rename.contributions
    monkeypatch.setattr(project_rename, 'contributions', lambda hook:
                        (*owners(hook), ('failing-owner', fail)) if hook == 'project.rename_transaction' else owners(hook))
    with pytest.raises(RuntimeError,match='after-scope-owner'):
        project_rename.rename_project('Old','New','alice',execution_control=_Residents())
    assert rows(store)==before
    assert world['old_root'].exists() and not world['new_root'].exists()
    assert get_registry_store().get('resident',ACTIVE)['attributes']['principal_hierarchy']['scope_ids']==['Old']


def test_scope_row_lock_keeps_a_concurrent_identity_edit(scopes):
    world,store=scopes
    held,release=Event(),Event()
    def ordinary():
        with store.database.transaction() as c:
            c.execute("UPDATE residents SET title='concurrent',principal_hierarchy_json=jsonb_set(principal_hierarchy_json,'{scope_ids}',%s::jsonb) WHERE resident_id=%s",(json.dumps(['Old','OldX']),ACTIVE))
            held.set()
            assert release.wait(10)
    def rename():
        change=project_rename.ProjectRename('Old','New',world['old_root'],world['old_root'])
        return rewrite_project_database(change,apply=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer=pool.submit(ordinary)
        assert held.wait(10)
        mover=pool.submit(rename)
        try:
            with store.database.read() as c:
                deadline=time.monotonic()+5
                while time.monotonic()<deadline:
                    if c.execute("SELECT count(*) FROM pg_locks WHERE NOT granted AND locktype='transactionid'").fetchone()[0]:
                        break
                    time.sleep(.01)
                else:
                    pytest.fail('scope owner did not wait for identity row')
        finally:
            release.set()
        writer.result(10)
        mover.result(10)
    current=read_records([ACTIVE])[ACTIVE]
    assert current['title']=='concurrent'
    assert current['principal_hierarchy']['scope_ids']==['New','OldX']


def test_existing_resident_writer_cannot_restore_a_pre_rename_project_scope(scopes):
    world,store=scopes
    snapshot=read_records([ACTIVE])[ACTIVE]
    change=project_rename.ProjectRename('Old','New',world['old_root'],world['old_root'])
    rewrite_project_database(change,apply=True)
    # The same storage entry used by save_resident_record receives a stale
    # runtime snapshot; its Project is a read projection, not new authority.
    store.put_resident_record(ACTIVE,snapshot)
    assert read_records([ACTIVE])[ACTIVE]['principal_hierarchy']['scope_ids']==['New']
    from management_portal.society_service.resident.record_domain import save_resident_record
    save_resident_record(snapshot)
    current=read_records([ACTIVE])[ACTIVE]
    assert current['project_id']=='New'
    assert current['principal_hierarchy']['scope_ids']==['New']
    with store.database.snapshot() as c:
        queued=c.execute(f"SELECT payload->'record' AS payload_json FROM {pub.tasks.table()} WHERE kind='{pub.tasks.PROJECTION}' AND subject=%s ORDER BY created_at DESC LIMIT 1",(ACTIVE,)).fetchone()[0]
        assert queued['principal_hierarchy']['scope_ids']==['New']
        assert queued['project_id']=='New'


def test_unknown_assignment_shapes_are_not_interpreted_as_projects():
    for value in (None, {}, {'level':['project'],'category':'project_leader','scope_ids':['Old']},
                  {'level':'project','category':'future_scope','scope_ids':['Old']},
                  {'level':'user','category':'personal_ama','scope_ids':['Old']},
                  {'level':'project','category':'project_leader','scope_ids':['Old'],'extension':'Old'}):
        assert hierarchy.renamed_project_assignment(value,'Old','New') == value
