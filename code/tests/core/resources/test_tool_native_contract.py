"""Native MCP resource contract and explicit retained-data cutover.

:module: resource.service
"""
import copy
import pytest

from management_portal.resources import tool_store
from management_portal.resources.providers import tool
from management_portal.tools.tool_mounts import validate_mcp_connection
from tests.support.tool_resource_test_support import service, FIELDS
from tests.support.conversation_projection_authority_test_support import _repository
from tests.support.resident_execution_test_support import resident_record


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
    existing = {item['resource_id']: item for item in tool_store.list_tools()}
    fields = FIELDS | {'description': '界' * 87381, 'usage': 'x'}
    record = service.register('tool', fields, actor='alice')
    assert len((record['description'] + record['usage']).encode()) == 256 * 1024
    with pytest.raises(ValueError):
        service.update(record['resource_id'], {'usage': 'xx'}, actor='alice')
    assert service.get(record['resource_id'], actor='alice') == record
    with pytest.raises(ValueError):
        service.register('tool', fields | {'usage': 'xx'}, actor='alice')
    current = {item['resource_id']: item for item in tool_store.list_tools()}
    assert current.keys() - existing.keys() == {record['resource_id']}
    assert current == existing | {record['resource_id']: record}






@pytest.mark.parametrize('capabilities', [[], ['echo']])
def test_mcp_selection_uses_the_real_tool_type_and_rejects_subsets(service, resident_record, capabilities):
    from management_portal.society_service.resident import execution_domain as owner
    from management_portal.society_service.resident import catalog as resident_catalog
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
