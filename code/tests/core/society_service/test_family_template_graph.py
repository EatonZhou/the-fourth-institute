"""Recipe projection, editing and installation use the executing Family owner.

:module: platform.core
"""
from copy import deepcopy
import pytest

from management_portal.society_service.family import tasks as family_tasks
from management_portal.society_service.family.definition import FAMILY_ROUTER_SCRIPT, family_elements
from management_portal.society_service.templates import familize
from management_portal.society_service.templates.registry import TemplateError
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import lineage, charters, future_creation_store, resident, graph  # noqa: F401


def test_family_recipe_graph_saves_installs_and_survives_reconciliation(lineage, charters):
    source = next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key') == 'family')
    assert 'graph' not in source['editor']  # The shelf does not load every full graph.
    before = graph(lineage)
    original = ok('GetTemplate', {'template_id': source['template_id']})['template']
    projection = original['editor']['graph']
    assert projection == ok('GetTemplate', {'template_id': source['template_id']})['template']['editor']['graph']
    assert graph(lineage) == before  # Reading a recipe creates no runtime objects.
    recipe = deepcopy(source['body'])
    router_source = ok('GetTemplate', {'template_id': recipe['role_templates']['router']})['template']
    router_recipe = deepcopy(router_source['body'])
    duty_templates = [ok('GetTemplate', {'template_id': ref})['template'] for ref in router_recipe['duties']]
    route = next(t for t in duty_templates if t['body']['organization']['task'] == 'route')
    route_body = deepcopy(route['body'])
    route_body['duty']['memory']['prompt'] = 'Only choose a qualified member.'
    route_body['organization']['prompt'] = 'Choose for ${facts} using ${guide_path} (${guide_version})'
    custom_route = ok('CreateTemplate', {'template': {'kind': 'structure', 'title': 'Edited route duty',
                            'parameters': route['parameters'], 'body': route_body}})['template']
    router_recipe['duties'][router_recipe['duties'].index(route['template_id'])] = custom_route['template_id']
    custom_router = ok('CreateTemplate', {'template': {'kind': 'role', 'title': 'Edited Router',
                                                        'body': router_recipe}})['template']
    recipe['role_templates']['router'] = custom_router['template_id']
    recipe['review_interval_seconds'] = 7200
    custom = ok('CreateTemplate', {'template': {'kind': 'familize', 'title': 'Edited Family', 'body': recipe}})['template']
    generated = custom['editor']['graph']['body']
    router = next(c for c in generated['components'] if c['key'] == 'router')
    assert router['config']['script'] == FAMILY_ROUTER_SCRIPT
    keys = {row['key'] for name in ('roles', 'components', 'wires') for row in generated[name]}
    assert all(w[end] in keys for w in generated['wires'] for end in ('source', 'target'))
    applied = ok('ApplyTemplate', {'lineage_id': lineage, 'template_id': custom['template_id'],
                                 'target': {'kind': 'resident', 'resident_ids': [resident(lineage, 'Member')]}})
    familize.sync_generated_structure(lineage)
    body = graph(lineage)
    block = next(b for b in body['function_blocks'] if b['id'] == applied['family_id'])
    installed_route = family_tasks.configured(body, block)['route']
    assert installed_route['guide'] == route_body['duty']['memory']['prompt']
    assert installed_route['prompt'] == route_body['organization']['prompt']
    timer_id = next(e['id'] for e in family_elements(body, block) if e.get('key') == 'periodic_review')
    assert next(c for c in body['program']['components'] if c['id'] == timer_id)['config']['interval_seconds'] == 7200
    assert ok('GetTemplate', {'template_id': source['template_id']})['template']['body'] == original['body']
    assert ok('GetTemplate', {'template_id': router_source['template_id']})['template']['body'] == router_source['body']
    published = ok('PublishTemplate', {'template_id': custom['template_id']})
    assert published['item']['body']['role_templates'] == recipe['role_templates']
    published_router = ok('PublishTemplate', {'template_id': custom_router['template_id']})
    assert published_router['item']['body']['duties'] == router_recipe['duties']


@pytest.mark.parametrize('tasks', [None, [], {'unknown': {'guide': 'x'}}, {'route': {'role': 'steward'}},
                                   {'route': {'guide': ''}}, {'route': {'prompt': 'Missing request'}},
                                   {'route': {'prompt': '${facts} ${unknown}'}}])
def test_invalid_task_edits_cannot_enter_a_recipe(tasks):
    with pytest.raises(TemplateError):
        familize.KIND.normalize({'body': {'tasks': tasks}})


def test_review_recipe_projects_its_real_owned_graph(lineage):
    source = next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key') == 'family_review')
    template = ok('GetTemplate', {'template_id': source['template_id']})['template']
    body = template['body']
    components = {row['key']: row for row in body['components']}
    assert {'periodic_review', 'notify_periodic_review_task', 'review_activity'} <= components.keys()
    assert any(binding['key'] == 'member_done' for binding in body['organization']['bindings'])
    assert body['duty']['memory']['prompt'] and body['organization']['prompt']
    assert components['periodic_review']['config']['interval_seconds'] == '{{organization.review_interval_seconds}}'
    assert next(p for p in template['parameters'] if p['name'] == 'review_interval_seconds')['default'] == 86400
