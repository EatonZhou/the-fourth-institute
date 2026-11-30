"""Accepted live events are independent of editable discovery facts.

:module: resource.service
"""
import pytest
from psycopg.types.json import Jsonb
from management_portal.resources.registry_store import RegistryStore
from management_portal.resources import live_source_store as owner
from tests.support.directory_fixture_support import directory_owners  # noqa: F401

COL='domain_live_sources'
RID='resident_123456abcdef'

@pytest.mark.usefixtures('directory_owners')
def test_selection_keeps_original_event_but_excludes_unselected_and_device_history():
    from management_portal.distribution.database import read_snapshot
    from management_portal.distribution.selection import _ExportScope
    store=RegistryStore()
    event={'resource_id':RID,'title':'original event','future':{'raw':[None,True]}}
    with store.writer(COL,'resident') as w:
        w.put(COL,RID,event)
        w.put('resident',RID,{'resource_id':RID,'title':'independent edit'})
        w.put(COL,'resident_111111111111',{'private':'unselected'})
        w.put(COL,'device_111111111111',{'credentials':'opaque historical credential'})
    with read_snapshot() as snap:
        scope=object.__new__(_ExportScope);scope.source=snap;scope.rows={};scope.index={}
        scope.ids={RID,'device_111111111111'};scope.projects=set();scope.projection_scope={'repositories':{}}
        scope._collect_registry();scope._collect_resource_settings()
        rows=scope.rows['resource_registry','domain_live_records']
        assert len(rows)==1 and rows[0]['document_json']==event
        assert all(r['collection']!=COL for r in scope.registry)
        assert COL in {r['collection'] for r in scope.rows['resource_registry','registry_collections']}
    assert store.get('resident',RID)['title']=='independent edit'
    assert store.get(COL,RID)==event

@pytest.mark.isolated_storage_shape
@pytest.mark.usefixtures('directory_owners')
def test_explicit_historical_initialization_preserves_values_versions_and_rejects_conflicts():
    from scripts.tfi_release_initialization import initialize_directory_dependencies
    store=RegistryStore();db=store.database
    event={'resource_id':RID,'schema':'past-label','opaque':{'keep':True}}
    with db.transaction() as c:
        c.execute('INSERT INTO registry_documents VALUES(%s,%s,7,%s)',(COL,RID,Jsonb(event)))
        c.execute('INSERT INTO registry_collections VALUES(%s,7)',(COL,))
        c.execute("SELECT setval('registry_revision_seq',7)")
    with pytest.raises(RuntimeError,match='owner transfer'):RegistryStore().install()
    with db.transaction() as c:initialize_directory_dependencies(c.raw)
    assert store.get(COL,RID)==event
    with db.transaction() as c:
        assert owner.import_restored(c,db.schema)==0
        assert c.execute('SELECT revision FROM domain_live_records').fetchone()[0]==7
        c.execute('INSERT INTO registry_documents VALUES(%s,%s,8,%s)',(COL,RID,Jsonb(event)))
    with pytest.raises(ValueError,match='authorities disagree'):
        with db.transaction() as c:owner.import_restored(c,db.schema)
    with db.read() as c:
        assert c.execute('SELECT revision FROM domain_live_records').fetchone()[0]==7
        assert c.execute('SELECT revision FROM registry_documents WHERE collection=%s',(COL,)).fetchone()[0]==8
