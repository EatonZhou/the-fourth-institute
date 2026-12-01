"""
:module: platform.core
"""
from copy import deepcopy
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import charters, future_creation_store, lineage, graph, resident
from management_portal.society_service.templates import family_graph, builtins, structure_layout


def _duty_sources(role):
    return {
        identity: ok('GetTemplate', {'template_id': identity})['template']
        for identity in role['body']['duties']
    }


def test_role_menus_and_bindings_are_derived_from_the_source_without_runtime_ids(lineage):
    sources=[t for t in ok('ListTemplates')['templates'] if t['kind']=='role']
    for source in sources:
        before=deepcopy(source['body'])
        detail=ok('GetTemplate',{'template_id':source['template_id']})['template']
        view=detail['editor']['graph']['body'];meta=view['presentation']
        assert meta['level']=='role'
        assert set(meta['residents'])=={source['body']['role_key']+'_resident'}
        owner=next(iter(meta['residents'].values()))
        duties = _duty_sources(source)
        assert {d['template_id']: d['key'] for d in owner['duties']} == {
            identity: item['body']['organization']['task'] for identity, item in duties.items()
        }
        assert [m['prompt'] for m in owner['memories']]==[m['prompt'] for m in source['body']['memories']]
        assert owner['source']['template_id']==source['template_id']
        visible = {item['key'] for section in ('roles', 'components', 'wires') for item in view[section]}
        assert set(meta['bindings']) <= visible
        assert all(use['component'] in visible for binding in meta['bindings'].values() for use in binding['uses'])
        assert all(b['direction'] in {'in','out','both','reference'} and b['uses'] for b in meta['bindings'].values())
        assert not any(b['key'] == 'member_done' for b in meta['bindings'].values())
        if source['body']['role_key'] == 'router':
            members = meta['bindings']['member_resident']
            assert (members['key'], members['cardinality']) == ('members', 'many')
            assert {u['component'] for u in members['uses']} >= {'router', 'route_relay'}
        else:
            assert 'member_resident' not in meta['bindings']
            assert any(edge['source'] == 'facade_resident' and edge.get('duty') == 'info_forward'
                       for edge in meta['interactions'])
            assert not any(use['component']=='router' and use['path'].startswith('config.') for use in meta['bindings']['router_resident']['uses'])
        assert set(meta['residents']).isdisjoint(meta['bindings'])
        assert not any(r['from']=='lineage_leader' for r in view['roles'])
        assert ok('GetTemplate',{'template_id':source['template_id']})['template']['body']==before


def test_executable_references_ignore_prose_and_keep_unbound_collection_ports():
    from management_portal.society_service.templates.presentation import references
    value={'invoke_profiles':{'effect':{'arguments':{'members':{'value':['{{members}}']},
        'family':{'value':'family.{{family}}.review'},'prompt':{'value':'{{unused}}'}}}},
        'script':'echo {{unused_script}}', 'description':'{{unused_description}}'}
    used=list(references(value))
    assert {key for key,_ in used}=={'members','family'}
    assert all('arguments' in path for _,path in used)
    script={'script':'# ${arguments.member_done}\nNotify recipient="${arguments.steward}"'}
    assert list(references(script))==[('steward_resident','config.script.arguments.steward')]
    assert list(references({'script': 'output message="RelayRequest member_id=$chosen"'})) == []
    assert list(references({'script': 'receipt=$(RelayRequest member_id="$chosen")'})) == [
        ('member_resident', 'config.script.RelayRequest.member_id')]


def test_duty_sentences_are_editable_source_titles_and_events_keep_event_names(lineage):
    from management_portal.society_service.templates import role_recipes

    for source in [t for t in ok('ListTemplates')['templates'] if t['kind'] == 'role']:
        duties = _duty_sources(source)
        assert duties
        for duty in duties.values():
            body = duty['body']
            assert body['duty']['description'] == role_recipes.DUTY_TITLES[body['organization']['task']]
    router = ok('GetTemplate', {'template_id': builtins.template_id('family_role_router')})['template']
    route = next(d for d in _duty_sources(router).values() if d['body']['organization']['task'] == 'route')
    assert route['body']['duty']['description'] == '门面收到消息后，将消息路由到最合适的成员处'
    components = router['editor']['graph']['body']['components']
    assert next(component for component in components if component['key'] == 'facade_inbox')['title'] == '门面收到消息'


def test_custom_duty_sentence_is_not_rewritten_by_builtin_refresh(lineage):
    from management_portal.society_service.templates import store

    router = ok('GetTemplate', {'template_id': builtins.template_id('family_role_router')})['template']
    source = next(d for d in _duty_sources(router).values() if d['body']['organization']['task'] == 'route')
    payload = {key: deepcopy(source[key]) for key in ('title', 'kind', 'body', 'parameters', 'targets')}
    edited = '自己的说明，保留我的表达'
    payload['body']['duty']['description'] = edited
    own = ok('CreateTemplate', {'template': payload})['template']
    ok('UpdateTemplate', {'template_id': source['template_id'], 'template': payload})
    store.install_builtins(builtins.definitions())
    listed = {t['template_id']: t for t in ok('ListTemplates')['templates']}
    for identity in (own['template_id'], source['template_id']):
        assert listed[identity]['body']['duty']['description'] == edited

    def projected_title():
        current = ok('GetTemplate', {'template_id': router['template_id']})['template']
        owner = current['editor']['graph']['body']['presentation']['residents']['router_resident']
        return next(d['title'] for d in owner['duties'] if d['key'] == 'route')

    assert projected_title() == edited
    body = deepcopy(router['body'])
    body['duties'] = [own['template_id'] if x == source['template_id'] else x for x in body['duties']]
    ok('UpdateTemplate', {'template_id': router['template_id'], 'template': {'body': body}})
    assert projected_title() == edited


def test_family_placement_uses_the_same_composed_graph_and_external_member_anchor(lineage,charters):
    source=ok('GetTemplate',{'template_id':builtins.template_id('family')})['template']
    view=source['editor']['graph']['body'];meta=view['presentation']
    assert set(meta['residents'])=={'facade_resident','router_resident','steward_resident'}
    for key in ('router','steward'):
        assert meta['residents'][key+'_resident']['source']['template_id']==source['body']['role_templates'][key]
    assert meta['bindings']['member_resident']['cardinality']=='many'
    member=resident(lineage,'Bound existing member')
    before=deepcopy(graph(lineage));point={'x':63,'y':42}
    result=ok('ApplyTemplate',{'lineage_id':lineage,'template_id':source['template_id'],
        'target':{'kind':'resident','resident_ids':[member],**point}})
    after=graph(lineage);parent=next(b for b in after['function_blocks'] if b.get('family'))
    expected=structure_layout.placed(view,point)
    assert parent['family']['members']==[member]
    assert next(n for n in after['nodes'] if n['id']==member)==next(n for n in before['nodes'] if n['id']==member)
    for key in ('facade','router','steward'):
        node=next(n for n in after['nodes'] if n['id']==parent['family'][key])
        assert {axis:node[axis] for axis in ('x','y')}==expected[key+'_resident']
    assert len(after['nodes'])==len(before['nodes'])+3


def test_duty_projection_keeps_primitives_and_explicit_external_bindings(lineage):
    source=ok('GetTemplate',{'template_id':builtins.template_id('family_review')})['template']
    body = source['body']
    assert source['kind'] == 'structure'
    assert body['organization']['holder'] == 'steward'
    assert body['organization']['task'] == 'review'
    assert body['components'] == body['wires'] == body['organization']['bindings'] == []
    target, = body['roles']
    assert (target['from'], target['key']) == ('target', 'ref__steward')
    route = ok('GetTemplate', {'template_id': builtins.template_id('family_duty_route')})['template']['body']
    assert route['components'] and route['wires'] and route['organization']['bindings']
    body = route
    target, = body['roles']
    assert target['from'] == 'target'
    elements = {component['key'] for component in body['components']}
    external = {binding['key'] for binding in body['organization']['bindings']}
    referenced = {wire[end] for wire in body['wires'] for end in ('source', 'target')}
    assert target['key'] not in elements | external
    assert referenced <= elements | external | {target['key']}
