"""Shared test fixtures for reader ai owner chain."""

from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode
from tests.support.cross_owner_storage_test_support import ACTOR, PROJECT


def bind_paper(owners, monkeypatch):
    from management_portal.workbench.store import Store
    from management_portal.workbench import service, native
    from management_portal.workbench import resource_provider as workbench
    from management_portal import society_service; from management_portal.web.views import resident_workspace_adapter as adapter
    configure_service_mode('society', 'local')
    configure_runtime(component='resource' if str('1') == '1' else '')
    for install in (workbench.install_resolver, workbench.install_mutation_provider):
        install(owners.resource)
    from management_portal.workbench.integration.resource_index_registries import WorkbenchAdapter
    index_adapter = WorkbenchAdapter()
    owners.index.adapter_layer.adapters[index_adapter.name] = index_adapter
    owners.index_store.publish_snapshot(index_adapter.name, [], {})
    from tests.support.permission_test_support import enable, Fact
    from management_portal.permission_system.facts import collect_portal_facts
    owners.permissions = enable(monkeypatch)
    owners.permissions.instance.sync(collect_portal_facts(owners.resource))
    # This fixture seeds the project before registering its operator.
    owners.permissions.users(ACTOR)
    owners.permissions.grant(ACTOR, PROJECT, "@full")
    owners.permissions.place(Fact('workbench', 'workbench_030303030177', {'lineage':owners.lineage_id}, creator=ACTOR))
    store = Store()
    projection = service.ProjectionService(store)
    monkeypatch.setattr(service, 'get_service', lambda: projection)
    monkeypatch.setattr(native, 'get_service', lambda: projection)
    monkeypatch.setattr(service, 'get_resource_service', lambda: owners.resource)
    app_id = 'workbench_030303030177'
    app = store.create(app_id, {'title':'Isolated Paper', 'builtin':'paper', 'project_ids':[PROJECT],
        'bindings': {'main': {'lineage_id':owners.lineage_id, 'residents':{'coordinator':owners.resident_id}}}}, ACTOR)
    store.publish(app_id, ACTOR, app['revision'])
    store.activate_builtin(app_id, ACTOR, previous_app_id='', name='paper')
    return native


def seed_legacy(owners, scope, *, migrate=True):
    """Install pre-upgrade data through isolated owners, never a production API."""
    from management_portal.hatg import isa_client
    from management_portal.workbench.service import get_service
    target = isa_client.call(ACTOR, 'CreateResident', {'lineage_id': owners.lineage_id,
        'title': 'Historical discussion', 'provider': 'codex'})
    store = get_service().store
    app = store.get('workbench_030303030177', ACTOR)
    app['bindings']['main']['residents'][scope] = target['resident_id']
    updated = store.update(app['workbench_id'], {'bindings': app['bindings']}, ACTOR, app['revision'])
    store.publish(app['workbench_id'], ACTOR, updated['revision'])
    from management_portal.permission_system.facts import collect_portal_facts
    owners.permissions.instance.sync(collect_portal_facts(owners.resource))
    # This fixture seeds the project before registering its operator.
    owners.permissions.users(ACTOR)
    owners.permissions.grant(ACTOR, PROJECT, "@full")
    if migrate:
        from scripts.migrate_paper_history import migrate_conversations
        with store.database.transaction() as conn:
            migrate_conversations(conn, app['workbench_id'], updated['revision'], 1)
    return {'resident_id': target['resident_id'], 'lineage_id': owners.lineage_id}
