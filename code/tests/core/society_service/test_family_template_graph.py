"""Recipe projection, editing and installation use the executing Family owner.

:module: platform.core
"""
from copy import deepcopy
import pytest

from management_portal.society_service.family import tasks as family_tasks
from management_portal.society_service.family.definition import FAMILY_ROUTER_SCRIPT
from management_portal.society_service.templates import familize
from management_portal.society_service.templates.registry import TemplateError
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import lineage, charters, future_creation_store, resident, graph  # noqa: F401


def test_family_recipe_graph_saves_installs_and_survives_reconciliation(lineage, charters, monkeypatch):
    from management_portal.society_service.templates import marketplace
    monkeypatch.setattr(marketplace, "is_admin", lambda actor: False)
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
    route = next(entry for entry in router_recipe['duties'] if entry['key'] == 'route')
    route_body = deepcopy(route['body'])
    route_body['duty']['memory']['prompt'] = 'Only choose a qualified member.'
    route_body['organization']['prompt'] = 'Choose for ${facts} using ${guide_path} (${guide_version})'
    route['body'] = route_body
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
    block = next(b for b in body['function_blocks'] if b['id'] == applied['function_block_id'])
    installed_route = family_tasks.configured(body, block)['route']
    assert installed_route['guide'] == route_body['duty']['memory']['prompt']
    assert installed_route['prompt'] == route_body['organization']['prompt']
    assert block['family']['review_interval_seconds'] == 7200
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
    steward = next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key') == 'family_role_steward')
    template = next(d for d in steward['body']['duties'] if d['key'] == 'review')
    body = template['body']
    assert body['organization']['task'] == 'review'
    assert body['components'] == [] and body['wires'] == []
    assert body['duty']['memory']['prompt'] and body['organization']['prompt']
    assert next(p for p in template['parameters'] if p['name'] == 'review_interval_seconds')['default'] == 86400


def test_family_projection_rewrites_nested_values_without_rewriting_keys():
    """Family 捕获只替换已映射 ID，递归保留嵌套键、外部 ID 及重复引用。"""
    from management_portal.society_service.templates import family_graph

    body, block, roles = family_graph.generate({})
    component_id = next(entry["id"] for entry in block["elements"] if entry["key"] == "router")
    component = next(item for item in body["program"]["components"] if item["id"] == component_id)
    member = roles["member"]
    external = "resident_ffffffffffff"
    source = {member: [{"refs": [member, external, "prefix:" + member, member[:-1]]}, member]}
    component["config"]["reference_probe"] = source
    projected = family_graph.project_body(body, block, roles, [block])
    router = next(item for item in projected["body"]["components"] if item["key"] == "router")
    local = "{{member_resident}}"
    assert router["config"]["reference_probe"] == {
        member: [{"refs": [local, external, "prefix:" + local, member[:-1]]}, local],
    }
    assert component["config"]["reference_probe"] == source
