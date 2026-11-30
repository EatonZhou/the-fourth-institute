"""Tool prompt and delivery consume structure rather than descriptive tags.

:module: resident.identity
"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from management_portal.execution.resident import capability_assembly as resident_capability_assembly, tool_prompt as resident_tool_prompt
from management_portal.execution.backend_contracts import BackendInvocation
from management_portal.execution.session.manager import RuntimeSession


@pytest.mark.parametrize('tag', [None, 'unrelated-format.v999', 77])
def test_tool_prompt_and_delivery_use_content_without_matching_format_tag(tag):
    doc = {'name': 'lookup', 'resource_id': 'tool_111111111111', 'title': 'Lookup',
           'description': 'Read records', 'usage': 'Use lookup'}
    assembly = {'tool_definitions': {doc['resource_id']: resident_capability_assembly.digest(doc)}, 'observations': [], 'tools': [
        {'ref': doc['resource_id'], 'alias': 'lookup', 'expose_schema': True}]}
    if tag is not None:
        assembly['schema'] = tag
    request = SimpleNamespace(metadata={'resident_id': 'resident_111111111111'},
        provider='codex', operation='turn', runtime_options={'resident_assembly': assembly})
    call = BackendInvocation(request, RuntimeSession('stateless', '', '', True),
                             'Question', '', False, True, resident_tool_definitions=(doc,))
    rendered, receipt = resident_tool_prompt.attach(call)
    assert 'Read records' in rendered.user_prompt and receipt
    events = []
    context = SimpleNamespace(emit=lambda name, data: events.append((name, data)))
    resident_capability_assembly.observe_delivery(call, context, completed=True,
                                                 available_names={'lookup'})
    assert events[0][0] == 'resident_capability_delivery'
    assert events[0][1]['delivery'] == 'sent'
    empty = replace(call, request=SimpleNamespace(metadata=request.metadata,
        provider='codex', operation='turn', runtime_options={}))
    assert resident_tool_prompt.attach(empty) == (empty, None)
    resident_capability_assembly.observe_delivery(empty, context, completed=True)
    assert len(events) == 1
