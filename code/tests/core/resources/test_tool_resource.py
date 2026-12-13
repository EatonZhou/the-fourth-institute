"""Tool resource ownership, write contracts, index and public permission behavior.

:module: resource.service
"""
from tests.support.tool_resource_test_support import FIELDS, service
import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from management_portal.resources import tool_store
from management_portal.resources.errors import ResourceOperationError, ResourceVersionConflict
from management_portal.resources.mutation_contracts import ResourceMutationValidationError
from management_portal.workbench.integration.resource_index_registries import ResourceRegistryAdapter
from management_portal.tools.tool_mounts import validate_mount, validate_mcp_connection
from tests.support.permission_test_support import permissions, Fact

MCP = {"schema": "tfi.mcp-connection.v1", 
       "transport": {"type": "stdio", "command": "/usr/bin/eda"}}




def test_service_crud_index_and_durable_audit(service, monkeypatch):
    from management_portal.resources import isa
    from management_portal.hatg import routing
    from management_portal.hatg.contracts import InstructionCall, InstructionContext

    monkeypatch.setattr(isa, '_service', lambda: service)
    identifiers = set()
    def execute(instruction, arguments, actor, *, key, version=None):
        result = routing.execute(InstructionCall(instruction, arguments, idempotency_key=key, expected_version=version),
                                 InstructionContext(actor, 'harness'))
        body = result.raise_for_error()
        identifiers.add(result.instruction_id)
        return body

    capabilities = service.capabilities("tool")
    assert all(capabilities[k] for k in ("indexed", "readable", "registerable", "updatable", "unregisterable"))
    assert set(capabilities['contracts']['register']['properties']) == {'name', 'title', 'description', 'usage', 'mount'}
    first = execute("RegisterResource", {"resource_type": "tool", "fields": FIELDS}, "alice", key="create-tool")["resource"]
    identifier = first['resource_id']
    replay = execute("RegisterResource", {"resource_type": "tool", "fields": FIELDS}, "alice", key="create-tool")
    assert replay["resource_id"] == identifier and replay["resource"]["version"] == first["version"]
    assert service.register("tool", FIELDS, actor="alice", operation_id="RegisterResource:create-tool") == first
    assert service.get(identifier, actor="bob") == first
    data, mime, _ = service.read_content(identifier, actor="bob")
    assert mime == "application/json" and json.loads(data) == first
    assert not {'owner', 'available', 'created_by', 'tool_key'} & first.keys()
    records, _ = ResourceRegistryAdapter().scan()
    assert next(r for r in records if r['resource_id'] == identifier)['summary'] == FIELDS['description']
    second = execute("UpdateResource", {"resource_id": identifier, "changes": {"description": "Revised"}},
                     "bob", key="update-tool", version="1")["resource"]
    assert second['version'] == 2 and second['usage'] == first['usage']
    with pytest.raises(ResourceVersionConflict):
        service.update(identifier, {"usage": "stale", "expected_version": "1"}, actor="alice")
    assert service.get(identifier, actor="bob") == second
    execute("UnregisterResource", {"resource_id": identifier}, "bob", key="delete-tool", version="2")
    with pytest.raises(KeyError):
        service.resolve(identifier, actor="alice")
    assert service._index().store.type_counts().get('tool', 0) == 0
    receipts = routing.kernel_for('resource', required=True).store
    audit = sorted((receipts.get(key) for key in identifiers), key=lambda row: row['created_at'])
    assert [row['instruction'] for row in audit] == ['RegisterResource', 'UpdateResource', 'UnregisterResource']
    assert [row['caller'] for row in audit] == ['alice', 'bob', 'bob']



@pytest.mark.parametrize('extra', [{'owner': 'x'}, {'available': True}, {'tool_key': 'builtin:x'}, {'project_ids': ['x']}])
def test_public_contract_rejects_non_fields(service, extra):
    with pytest.raises(ResourceMutationValidationError):
        service.register("tool", FIELDS | extra, actor="alice")
    assert tool_store.list_tools() == []


def test_search_index_bounds_summary_and_excludes_usage(service):
    fields = {**FIELDS, "description": "x" * 17000, "usage": "UNINDEXED" * 3000}
    first = service.register("tool", fields, actor="alice")
    assert first["usage"] == fields["usage"]
    records, _ = ResourceRegistryAdapter().scan()
    row = next(record for record in records if record["resource_id"] == first["resource_id"])
    assert row["summary"] == "x" * 500
    assert "UNINDEXED" not in json.dumps(row)


def test_mount_update_removal_and_builtin_protection(service):
    first = service.register('tool', FIELDS | {'name': 'eda', 'mount': {'type': 'mcp', 'connection': MCP}}, actor='alice')
    assert first['mount']['connection'] == MCP
    second = service.update(first['resource_id'], {'mount': None}, actor='bob')
    assert 'mount' not in second
    store = tool_store.get_tool_store()
    builtin = {**second, 'tool_key': 'builtin:retired', 'mount': {'type': 'builtin', 'name': 'RetiredFunction'}}
    with store.writer('tool') as writer:
        writer.put('tool', first['resource_id'], builtin)
    assert service.resolve(first['resource_id'], actor='alice')['exists']
    assert tool_store.get_tool_by_key('builtin:retired') == builtin
    for action in (lambda: service.update(first['resource_id'], {'title': 'changed'}, actor='alice'),
                   lambda: service.unregister(first['resource_id'], actor='alice')):
        with pytest.raises(ResourceOperationError) as error:
            action()
        assert error.value.code == 'resource.tool_builtin_readonly'
    assert tool_store.get_tool(first['resource_id']) == builtin


def registration_tasks(resource_id):
    from management_common.tasks.schema import task_table
    from management_common.tasks import store

    with store.database().readonly_snapshot() as conn:
        return conn.execute(f"SELECT * FROM {task_table()} WHERE kind='resource-registration' "
                            "AND subject=%s ORDER BY task_id", (resource_id,)).fetchall()


def test_index_initialization_does_not_migrate_documents_or_audit(service):
    first = service.register('tool', FIELDS | {'name': 'eda', 'mount': {'type': 'mcp', 'connection': MCP}}, actor='alice')
    store = tool_store.get_tool_store()
    retained = dict(first)
    retained.pop('name')
    with store.writer('tool') as writer:
        writer.put('tool', first['resource_id'], retained)
    before = store.documents('tool')
    audit = registration_tasks(first['resource_id'])
    assert len(audit) == 1 and audit[0]['state'] == 'succeeded'
    tool_store.install_tool_storage()
    tool_store.install_tool_storage()
    assert store.documents('tool') == before
    assert registration_tasks(first['resource_id']) == audit


def test_database_enforces_unique_builtin_key(service):
    import psycopg
    tool_store.install_tool_storage()
    first = service.register('tool', FIELDS, actor='alice')
    other = service.register('tool', FIELDS, actor='bob')
    store = tool_store.get_tool_store()
    with store.writer('tool') as writer:
        writer.put('tool', first['resource_id'], first | {'tool_key': 'builtin:x'})
    with pytest.raises(psycopg.errors.UniqueViolation):
        with store.writer('tool') as writer:
            writer.put('tool', other['resource_id'], other | {'tool_key': 'builtin:x'})
    assert tool_store.get_tool(other['resource_id']) == other


def test_public_permissions_allow_user_and_resident_crud(service, permissions):
    from management_portal import permission_system
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    from management_portal.resources import isa
    from unittest.mock import patch
    resident = 'resident_0123456789ab'
    permissions.users('alice', category='intern')
    permissions.place(Fact('lineage', 'lineage_0123456789ab', {}),
                      Fact('resident', resident, {'lineage': 'lineage_0123456789ab'}))
    with patch.object(isa, '_service', lambda: service):
        created = routing.execute(InstructionCall('RegisterResource', {'resource_type':'tool', 'fields':FIELDS}),
                                  InstructionContext('alice', 'harness')).raise_for_error()
        identifier = created['resource_id']
        assert permissions.holds(resident, '@admin', identifier)
        assert permissions.holds('alice', '@admin', identifier)
        routing.execute(InstructionCall('UpdateResource', {'resource_id':identifier, 'changes':{'title':'Changed'}}),
                        InstructionContext(resident, 'harness')).raise_for_error()
        routing.execute(InstructionCall('UnregisterResource', {'resource_id':identifier}),
                        InstructionContext(resident, 'harness')).raise_for_error()


def test_concurrent_cas_allows_only_one_writer(service):
    first = service.register('tool', FIELDS, actor='alice')
    def update(title):
        try:
            return tool_store.update_tool(first['resource_id'], {'title':title, 'expected_version':'1'}, actor='alice')['version']
        except ResourceVersionConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, ['A','B']), key=str) == [2, 'conflict']


@pytest.mark.parametrize('transport', [
    {'type':'stdio', 'command':'/bin/tool', 'env':{'TOKEN':'secret'}},
    {'type':'streamable_http', 'url':'https://a:secret@example.com/mcp'},
    {'type':'streamable_http', 'url':'https://example.com/mcp?token=secret'},
    {'type':'streamable_http', 'url':'https://example.com/mcp', 'headers':{'Authorization':'secret'}},
])
def test_mcp_rejects_invalid_connection_without_echoing_secrets(transport):
    with pytest.raises(ValueError) as error:
        validate_mcp_connection(MCP | {'transport':transport})
    assert 'secret' not in str(error.value)


def test_mount_adapter_validation_uses_actual_portal_names():
    from management_portal.tools.tool_mounts import BUILTIN_MODULES
    for name in BUILTIN_MODULES:
        assert validate_mount({'type':'builtin', 'name':name}) == {'type':'builtin', 'name':name}
    with pytest.raises(ValueError):
        validate_mount({'type':'builtin', 'name':'not_installed'})
    for url in ['https://example.com/mcp', 'http://127.0.0.1/mcp', 'http://[::1]/mcp']:
        doc = MCP | {'transport': {'type':'streamable_http', 'url':url, 'headers':{'Authorization':{'ref':'article_0123456789ab/file/key'}}}}
        before = copy.deepcopy(doc)
        assert validate_mcp_connection(doc) == doc
        assert doc == before


def test_exact_search_does_not_replace_missing_tool_child_with_root(service):
    tool = service.register('tool', FIELDS, actor='alice')
    assert service.query(q=tool['resource_id'] + '/missing', actor='alice')['total'] == 0


def test_search_catalog_and_isa_versioned_update(service):
    from management_portal.resources import isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    from unittest.mock import patch
    first = service.register('tool', FIELDS, actor='alice')
    index = service._index()
    records, state = ResourceRegistryAdapter().scan()
    from management_portal.resources.resource_index_records import ChangeSet
    index.store.apply(ChangeSet('resource_registry', tuple(records), source_state=state))
    result = service.query(resource_types=['tool'], q='EDA', actor='alice', include_attributes=True)
    assert result['total'] == 1
    assert result['resources'][0]['resource_id'] == first['resource_id']
    assert 'mount' not in result['resources'][0]['attributes']
    assert 'mount_type' not in result['resources'][0]['attributes']
    with patch.object(isa, '_service', lambda: service):
        response = routing.execute(InstructionCall('UpdateResource',
            {'resource_id':first['resource_id'], 'changes':{'usage':'new'}}, expected_version='1'),
            InstructionContext('alice', 'harness')).raise_for_error()
    assert response['version'] == '2'


@pytest.mark.parametrize('mount', [None, {'type':'builtin', 'name':'hatg_instruction'}, {'type':'mcp', 'connection':MCP}])
def test_search_mount_summary_without_body_or_connection(service, monkeypatch, mount):
    from management_portal.resources import isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    from management_portal.resources.resource_index_records import ChangeSet
    first = service.register('tool', FIELDS | ({'name':'eda', 'mount':mount} if mount else {}), actor='alice')
    records, state = ResourceRegistryAdapter().scan()
    projected = next(r for r in records if r['resource_id'] == first['resource_id'])
    assert 'mount' not in projected['attributes']
    assert ('mount_type' in projected['attributes']) == bool(mount)
    service._index().store.apply(ChangeSet('resource_registry', tuple(records), source_state=state))
    monkeypatch.setattr(isa, '_service', lambda: service)
    monkeypatch.setattr(service, 'read_content', lambda *_a, **_k: pytest.fail('search read a body'))
    for query in ('EDA', first['resource_id']):
        response = routing.execute(InstructionCall('SearchResources', {'resource_type':'tool', 'q':query}),
                                   InstructionContext('alice', 'harness')).raise_for_error()
        item, = response['items']
        assert item['resource_id'] == first['resource_id']
        assert item.get('mount_type') == (mount['type'] if mount else None)
        assert ('mount_type' in item) == bool(mount)
        assert not {'mount', 'connection', 'attributes', 'tool_key'} & item.keys()
        assert '/usr/bin/eda' not in json.dumps(item)


def test_search_mount_summary_does_not_change_other_types(service, monkeypatch):
    from management_portal.resources import isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    monkeypatch.setattr(isa, '_service', lambda: service)
    monkeypatch.setattr(service, 'query', lambda **_: {'resources':[
        {'resource_id':'article_123456abcdef','resource_type':'article','title':'Other',
         'attributes':{'mount_type':'mcp'}}], 'total':1})
    response = routing.execute(InstructionCall('SearchResources', {}), InstructionContext('alice', 'harness')).raise_for_error()
    assert 'mount_type' not in response['items'][0]


@pytest.mark.parametrize('operation', ['RegisterResource', 'UpdateResource', 'UnregisterResource'])
def test_tool_crud_real_par_denial_at_entry(service, permissions, monkeypatch, operation):
    from management_portal.resources import isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    permissions.users('alice', category='intern')
    monkeypatch.setattr(isa, '_service', lambda: service)
    first = routing.execute(InstructionCall('RegisterResource', {'resource_type':'tool', 'fields':FIELDS}),
                            InstructionContext('alice','harness')).raise_for_error()
    permissions.deny('alice', '@portal', '@actions')
    args = {'resource_type':'tool','fields':FIELDS} if operation == 'RegisterResource' else {'resource_id':first['resource_id']}
    if operation == 'UpdateResource': args['changes'] = {'title':'forbidden'}
    result = routing.execute(InstructionCall(operation, args), InstructionContext('alice','harness'))
    assert result.error['code'] == 'instruction.forbidden'
    assert result.error['commit_state'] == 'not_committed'
    assert tool_store.get_tool(first['resource_id'])['version'] == 1


def test_tool_unregister_version_precheck_and_builtin_json_at_real_entry(service, permissions, monkeypatch):
    from management_portal.resources import isa
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.hatg import routing
    permissions.users('alice', category='intern')
    monkeypatch.setattr(isa, '_service', lambda: service)
    context = InstructionContext('alice','harness')
    first = routing.execute(InstructionCall('RegisterResource', {'resource_type':'tool','fields':FIELDS}), context).raise_for_error()
    identifier = first['resource_id']
    stale = routing.execute(InstructionCall('UnregisterResource', {'resource_id':identifier}, expected_version='999'), context)
    assert stale.error['code'] == 'instruction.version_conflict'
    assert tool_store.get_tool(identifier)['version'] == 1
    routing.execute(InstructionCall('UnregisterResource', {'resource_id':identifier}, expected_version='1'), context).raise_for_error()
    builtin = service.register('tool', FIELDS, actor='alice')
    builtin['tool_key'] = 'builtin:retired'
    with tool_store.get_tool_store().writer('tool') as writer:
        writer.put('tool', builtin['resource_id'], builtin)
    body = routing.execute(InstructionCall('ReadResource', {'address':builtin['resource_id']}), context).raise_for_error()
    assert json.loads(body['text'])['tool_key'] == 'builtin:retired'
    for operation in ('UpdateResource','UnregisterResource'):
        args = {'resource_id':builtin['resource_id']}
        if operation == 'UpdateResource': args['changes'] = {'title':'no'}
        rejected = routing.execute(InstructionCall(operation,args), context)
        assert rejected.status == 'failed'
        assert rejected.error['code'] == 'instruction.forbidden'
        assert '内置工具' in rejected.error['message']
        assert rejected.error['commit_state'] == 'unknown'
        assert tool_store.get_tool(builtin['resource_id']) == builtin


@pytest.mark.parametrize('label', ['missing', '2025-06-18', 'opaque-label', None, {'note': 'self-description'}])
def test_mcp_schema_label_is_optional_description_without_rewriting(service, label):
    document = copy.deepcopy(MCP)
    if label == 'missing':
        document.pop('schema', None)
    else:
        document['schema'] = label
    original = copy.deepcopy(document)
    expected = original
    assert validate_mcp_connection(document) == expected
    assert document == original
    fields = FIELDS | {'name': 'eda', 'mount': {'type': 'mcp', 'connection': document}}
    registered = service.register('tool', fields, actor='alice', operation_id='label-registration')
    assert registered['mount']['connection'] == expected
    assert service.register('tool', fields, actor='alice', operation_id='label-registration') == registered
    assert service.get(registered['resource_id'], actor='alice') == registered
    records = registration_tasks(registered['resource_id'])
    assert len(records) == 1 and records[0]['actor'] == 'alice' and records[0]['state'] == 'succeeded'
    assert registered['version'] == 1  # Reading the label never creates a migration/version.
    with pytest.raises(ValueError, match='invalid_connection'):
        validate_mcp_connection(document | {'unknown_business_option': True})


@pytest.mark.parametrize("name", [None, "", "a__b", "x" * 21, "ptl_user", "portal", "paper", "bad-dash"])
def test_mounted_tool_requires_valid_name(service, name):
    fields = {**FIELDS, "mount": {"type": "mcp", "connection": MCP}}
    if name is not None:
        fields["name"] = name
    with pytest.raises(ValueError):
        service.register("tool", fields, actor="alice")


def test_name_uniqueness_on_create_and_update(service):
    first = service.register("tool", {**FIELDS, "name": "PTL_eda"}, actor="alice")
    with pytest.raises(ResourceOperationError):
        service.register("tool", {**FIELDS, "name": "PTL_eda"}, actor="alice")
    other = service.register("tool", FIELDS, actor="alice")
    with pytest.raises(ResourceOperationError):
        service.update(other["resource_id"], {"name": first["name"]}, actor="alice")

def test_discovery_identifies_user_named_builtin_mount(service):
    fields = dict(FIELDS, name="reader", mount={"type": "builtin", "name": "pulse"})
    record = service.register("tool", fields, actor="alice")
    service.register("tool", FIELDS, actor="alice")
    assert [dict(row) for row in tool_store.builtin_mount_identities()] == [
        {"resource_id": record["resource_id"], "tool_key": None, "name": "reader", "module": "pulse"}]


def test_scoped_tool_commits_its_reservation_allocation_and_owner_together(service, monkeypatch):
    from management_common.resource.lifecycle import LifecycleStore, lifecycle_scope
    ledger = service._registrations
    lifecycle = LifecycleStore()
    scope = lifecycle.open('tool-test', actor='alice', run_id='run', case_id='tool')
    with lifecycle_scope(scope, actor='alice'):
        with monkeypatch.context() as patch:
            def reject(*args, **kwargs):
                raise ValueError('name validation failed')
            patch.setattr(tool_store, '_check_name', reject)
            with pytest.raises(ValueError, match='name validation failed'):
                service.register('tool', FIELDS, actor='alice', operation_id='test-tool')
        rid = ledger.existing('tool', FIELDS, actor='alice', operation_id='test-tool')
        with ledger._database.read() as conn:
            row = ledger._find(conn, ledger._key('alice', 'test-tool'))
            assert row['state'] == 'queued' and row['last_error']
        assert not lifecycle.owns(scope, rid)
        created = service.register('tool', FIELDS, actor='alice', operation_id='test-tool')
        assert created['resource_id'] == rid and lifecycle.owns(scope, rid)
        service.unregister(rid, actor='alice')
        evidence = ledger.verify_deleted('tool', FIELDS, actor='alice', operation_id='test-tool', resource_id=rid)
        assert evidence['completed'] and evidence['deleted']
