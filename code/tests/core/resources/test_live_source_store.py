"""Accepted live events are independent of editable discovery facts.

:module: resource.service
"""
import pytest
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
        scope._collect_registry(destinations={});scope._collect_resource_settings()
        rows=scope.rows['resource_registry','domain_live_records']
        assert len(rows)==1 and rows[0]['document_json']==event
        assert ('resource_registry', 'registry_documents') not in scope.rows
        assert COL in {r['collection'] for r in scope.rows['resource_registry','registry_collections']}
    assert store.get('resident',RID)['title']=='independent edit'
    assert store.get(COL,RID)==event

@pytest.mark.isolated_storage_shape
@pytest.mark.usefixtures('directory_owners')
def test_offline_import_preserves_event_and_revision():
    from psycopg.types.json import Jsonb

    store = RegistryStore()
    event = {"resource_id": RID, "schema": "past-label", "opaque": {"keep": True}}
    with store.database.transaction() as connection:
        connection.execute("INSERT INTO domain_live_records VALUES (%s,%s,7,%s)", (COL, RID, Jsonb(event)))
        assert owner.import_restored(connection, store.database.schema) == 0
        assert owner.import_restored(connection, store.database.schema) == 0
        revision, document = connection.execute(
            "SELECT revision,document_json FROM domain_live_records WHERE document_id=%s", (RID,)
        ).fetchone()
        assert (revision, document) == (7, event)
