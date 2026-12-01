"""Shared fixtures and builders for family familize."""

from __future__ import annotations

import copy

import pytest
from management_portal.society_service.resident import intake_domain as resident_intake_domain
from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import future_creation_store, graph, lineage, resident


@pytest.fixture
def charters(monkeypatch):
    sent = []
    monkeypatch.setattr(
        resident_intake_domain, "deliver_resident_message_content",
        lambda resident_id, actor, content, **options: sent.append(
            (resident_id, content, options.get("activation_policy", ""), actor),
        ) or {},
    )
    return sent


@pytest.fixture
def legacy_family(lineage, charters):
    """Stored pre-role graph, for the still-supported legacy wire migration."""
    source = next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key') == 'family')
    recipe = {k: copy.deepcopy(source[k]) for k in ('kind', 'category', 'title', 'description', 'targets', 'parameters', 'body')}
    recipe['body'].pop('role_templates', None)
    saved = ok('CreateTemplate', {'template': recipe})['template']
    result = ok('ApplyTemplate', {'lineage_id': lineage, 'template_id': saved['template_id'],
        'target': {'kind': 'resident', 'resident_ids': [resident(lineage, 'Legacy A')]}})
    body = graph(lineage)
    block = next(b for b in body['function_blocks'] if b['id'] == result['function_block_id'])
    assert not block['family'].get('role_bindings')
    return body, block
