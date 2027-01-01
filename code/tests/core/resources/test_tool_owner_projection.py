"""Tool authority is shared by index and distribution readers.

:module: resource.service
"""
from management_portal.resources import tool_store
from management_portal.resources.registry_store import get_registry_store
from tests.support.tool_resource_test_support import FIELDS

def test_projection_and_export_read_only_the_tool_authority():
    from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter
    from management_portal.distribution.selection import _ExportScope
    from management_portal.distribution.candidate_records import current_records
    rid='tool_0123456789ab'
    tool_store.register_tool(FIELDS,resource_id=rid,actor='alice')
    registry=get_registry_store()
    from management_portal.resources.registry_store import collection_tables
    assert 'tool' not in collection_tables()
    adapter=ResourceRegistryAdapter()
    records,_=adapter.scan()
    projected=next(row for row in records if row['resource_id']==rid)
    assert adapter.scan_changes(['registry:tool/'+rid],[],{}).upserts[0]['resource_id']==rid
    class Source:
        def rows(self,schema,table,predicates=None,**_):
            if schema!='resource_registry':return []
            with registry.database.read_current() as c:
                rows=[dict(row) for row in c.execute(f'SELECT * FROM "{registry.database.schema}"."{table}"').fetchall()]
            return [row for row in rows if all(row[k] in values for k,values in (predicates or {}).items())]
    source=Source()
    scope=_ExportScope.__new__(_ExportScope)
    scope.source,scope.ids,scope.index,scope.rows=source,{rid},{rid:projected},{}
    scope.projects = set()
    scope._collect_registry(destinations={})
    assert ('resource_registry','registry_documents') not in scope.rows
    assert scope.rows['resource_registry','tool_records'][0]['document_json']==tool_store.get_tool(rid)
    assert rid in current_records(source,{rid:projected})
    tool_store.unregister_tool(rid,actor='alice')
    assert current_records(source,{rid:projected})=={}
    assert adapter.scan_changes(['registry:tool/'+rid],[],{}).deletes==(rid,)
