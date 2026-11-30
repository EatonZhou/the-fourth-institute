"""Normal creation and Fork never invoke migration or global history fallback.

:module: resident.fork-handoff
"""
from tests.support.resident_execution_test_support import resident_record


def test_normal_create_and_full_fork_do_not_call_migration_or_catalog_scan(resident_record,monkeypatch,tmp_path):
    from management_portal.society_service.resident import domain as backend
    from management_portal.society_service.resident import catalog as resident_catalog
    from management_portal.society_service.domain_ports import execution_port
    from tests.support.fork_context_test_support import record_session_turn
    from management_portal.resource_composition import initialize_installed_dependencies
    from management_portal.resources.registry_store import get_registry_store
    from management_common.directory.retention import RetentionStore
    get_registry_store()._ensure()
    RetentionStore()
    with resident_catalog.get_catalog().state_store.database.transaction() as c:
        initialize_installed_dependencies(c)
    record_session_turn(resident_record)
    def forbidden(*a,**kw):
        raise AssertionError('normal Create/Fork reached migration or a whole-catalog read')
    monkeypatch.setattr(resident_catalog.ResidentCatalog,'all',forbidden)
    monkeypatch.setattr(resident_catalog.ResidentCatalog,'snapshot',forbidden)
    from management_portal.society_service import project_folders
    monkeypatch.setattr(project_folders,"project_root_for_id",lambda _:tmp_path)
    calls=[];snapshot=execution_port.agent_context_snapshot
    def traced(source_id,**kwargs):
        calls.append((source_id,kwargs))
        return snapshot(source_id,**kwargs)
    monkeypatch.setattr(execution_port,'agent_context_snapshot',traced)
    created=backend.register_resident({'title':'Boundary new','project_id':resident_record['project_id'],'backend':'codex','mode':'new_session'},'CASE-A')
    assert created['resident_id'] and not calls
    child=backend.create_resident_full_context_fork(resident_record['resident_id'],'CASE-A',defer_backend_start=True)
    assert child['resident_id']!=resident_record['resident_id']
    assert len(calls)==1 and calls[0][0]==resident_record['resident_id']
    assert not calls[0][1].get('through_message_id')
