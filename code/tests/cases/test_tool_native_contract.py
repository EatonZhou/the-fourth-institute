"""Native MCP resource contract and explicit retained-data cutover.

:module: resource.service
"""
import copy
import pytest

from management_portal.resources import tool_migration, tool_store
from management_portal.resources.providers import tool
from management_portal.tool_mounts import validate_mcp_connection
from tests.cases.test_tool_resource import service, FIELDS
from tests.cases.test_conversation_projection_authority import _repository
from tests.cases.resident_execution_test_support import resident_record


@pytest.mark.parametrize('transport', [
    {'type': 'stdio', 'command': 'npx', 'args': ['x' * 5000] * 129, 'cwd': 'work',
     'env': {'TOKEN': {'ref': 'article_123456abcdef/file/token'}}},
    {'type': 'streamable_http', 'url': 'http://internal.example/mcp',
     'headers': {'MCP-Protocol-Version': {'ref': 'article_123456abcdef/file/version'}}},
])
def test_native_documents_are_stored_without_timeout_defaults(service, transport):
    doc = {'transport': transport, 'tool_timeout_seconds': 3600, 'startup_timeout_seconds': 0.01}
    assert validate_mcp_connection(doc) == doc
    record = service.register('tool', FIELDS | {'name': 'native', 'mount': {'type': 'mcp', 'connection': doc}}, actor='alice')
    assert service.get(record['resource_id'], actor='alice')['mount']['connection'] == doc
    bare = {'transport': transport}
    assert validate_mcp_connection(bare) == bare


@pytest.mark.parametrize('field,value', [
    ('protocol_version', '2025-06-18'), ('timeout_seconds', 30),
    ('tool_timeout_seconds', False), ('tool_timeout_seconds', 0),
    ('startup_timeout_seconds', -1), ('startup_timeout_seconds', float('inf')),
    ('tool_timeout_seconds', float('nan')), ('unknown', True),
])
def test_native_document_rejects_retired_and_invalid_fields(field, value):
    with pytest.raises(ValueError, match='invalid_connection'):
        validate_mcp_connection({'transport': {'type': 'stdio', 'command': 'npx'}, field: value})


@pytest.mark.parametrize('transport', [
    {'type': 'stdio', 'command': 'npx', 'env_allowlist': []},
    {'type': 'stdio', 'command': 'npx', 'env': {'TOKEN': 'secret'}},
    {'type': 'streamable_http', 'url': 'https://@host/mcp'},
    {'type': 'streamable_http', 'url': 'http://host/mcp?'},
    {'type': 'streamable_http', 'url': 'file:///tmp/server'},
    {'type': 'streamable_http', 'url': 'https://host', 'headers': {'Token': 'secret'}},
])
def test_native_connection_negatives_do_not_echo_credentials(transport):
    with pytest.raises(ValueError) as caught:
        validate_mcp_connection({'transport': transport})
    assert 'secret' not in str(caught.value)


def test_tool_size_is_utf8_bytes_and_update_failure_preserves_version(service):
    fields = FIELDS | {'description': '界' * 87381, 'usage': 'x'}
    record = service.register('tool', fields, actor='alice')
    assert len((record['description'] + record['usage']).encode()) == 256 * 1024
    with pytest.raises(ValueError):
        service.update(record['resource_id'], {'usage': 'xx'}, actor='alice')
    assert service.get(record['resource_id'], actor='alice') == record
    with pytest.raises(ValueError):
        service.register('tool', fields | {'usage': 'xx'}, actor='alice')
    assert len(tool_store.list_tools()) == 1


def test_mcp_cutover_preview_apply_audit_and_idempotency(tmp_path, monkeypatch):
    _repository(tmp_path)
    monkeypatch.setattr(tool, 'module_definitions', lambda: {})
    registry = tool_store.get_registry_store()
    rid = 'tool_123456abcdef'
    doc = {'protocol_version': 'old', 'timeout_seconds': 90,
           'transport': {'type': 'stdio', 'command': 'npx', 'env_allowlist': ['PATH'],
                         'env': {'KEY': {'ref': 'article_123456abcdef/file/key'}}}}
    old = dict(FIELDS, resource_id=rid, resource_type='tool', name='native', version=4,
               created_at='original', mount={'type': 'mcp', 'connection': doc})
    with registry.writer('tool') as writer:
        writer.put('tool', rid, old)
    assert tool_migration.migrate()['resource_updates'] == 1
    assert tool_store.get_tool(rid) == old and registry.documents('tool_versions') == {}
    # Failure after the resource write must roll back its revision and audit too.
    from management_portal.society_service import tool_selection_migration
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise RuntimeError('selection write interrupted')
        patch.setattr(tool_selection_migration, 'migrate_selections', interrupted)
        with pytest.raises(RuntimeError, match='interrupted'):
            tool_migration.migrate(apply=True)
    assert tool_store.get_tool(rid) == old and registry.documents('tool_versions') == {}
    assert tool_migration.migrate(apply=True)['resource_updates'] == 1
    updated = tool_store.get_tool(rid)
    expected = copy.deepcopy(doc)
    expected.pop('protocol_version')
    expected['tool_timeout_seconds'] = expected.pop('timeout_seconds')
    expected['transport'].pop('env_allowlist')
    assert updated['mount']['connection'] == expected
    assert updated['version'] == 5 and updated['created_at'] == 'original'
    audit, = registry.documents('tool_versions').values()
    assert audit['actor'] == 'system:migration' and audit['record'] == updated
    assert tool_migration.migrate(apply=True)['resource_updates'] == 0
    assert len(registry.documents('tool_versions')) == 1


def test_conflicting_mcp_timeouts_block_the_entire_cutover(tmp_path, monkeypatch):
    _repository(tmp_path)
    monkeypatch.setattr(tool, 'module_definitions', lambda: {})
    registry = tool_store.get_registry_store()
    with registry.writer('tool') as writer:
        for index, doc in enumerate([
            {'timeout_seconds': 60, 'protocol_version': 'old'},
            {'timeout_seconds': 60, 'tool_timeout_seconds': 90},
        ], 1):
            rid = f'tool_{index:012x}'
            writer.put('tool', rid, dict(FIELDS, name=f'native{index}', resource_id=rid,
                resource_type='tool', version=1, created_at='original',
                mount={'type': 'mcp', 'connection': {**doc, 'transport': {'type': 'stdio', 'command': 'npx'}}}))
    before = registry.documents('tool')
    for apply in (False, True):
        with pytest.raises(ValueError, match='Conflicting MCP'):
            tool_migration.migrate(apply=apply)
        assert registry.documents('tool') == before
        assert registry.documents('tool_versions') == {}


@pytest.mark.parametrize('capabilities', [[], ['echo']])
def test_mcp_selection_uses_the_real_tool_type_and_rejects_subsets(service, resident_record, capabilities):
    from management_portal.society_service import resident_execution_domain as owner
    from management_portal.society_service import resident_catalog
    record = service.register('tool', FIELDS | {'name': 'native', 'mount': {
        'type': 'mcp', 'connection': {'transport': {'type': 'stdio', 'command': 'npx'}}}}, actor='alice')
    rid = resident_record['resident_id']
    selected = {'tools': [{'ref': record['resource_id'], 'enabled': True, 'required': True}], 'skills': []}
    saved = owner.change_resident_runtime_settings(rid, 'CASE-A', {'capability_config': selected})
    with pytest.raises(ValueError, match='Only builtin'):
        owner.change_resident_runtime_settings(rid, 'CASE-A', {
            'expected_revision': saved['settings_revision'], 'capability_config': {
                'tools': [dict(selected['tools'][0], capabilities=capabilities)], 'skills': []}})
    read = owner.read_resident_runtime_settings(rid, 'CASE-A')
    assert read['settings_revision'] == saved['settings_revision']
    assert read['runtime_settings']['capability_config'] == selected
    stored = resident_catalog.get_catalog().state_store.read_resident_execution_settings(rid)
    assert stored['capability_config'] == selected
