"""Organization-relative duties use shared template references and store snapshots.

:module: lineage.family
"""
from copy import deepcopy

from management_portal.society_service import family_roles
from management_portal.society_service.family_duty_upgrade import upgrade
from management_portal.society_service.templates import store
from management_portal.society_service.templates.family_duty_sources import ORDER
from tests.cases.isa_test_support import ok, run
from tests.cases.test_family_familize import charters, future_creation_store, lineage, graph, resident
from tests.cases.test_template_store import permissions, users


def catalog():
    return {row['builtin_key']:row for row in ok('ListTemplates')['templates'] if row['builtin_key']}


def payload(row):
    return {key:deepcopy(row[key]) for key in store.CONTENT}


def test_ordered_references_and_atomic_store_bundle(lineage, users):
    templates=catalog()
    by_id={row['template_id']:row for row in templates.values()}
    for holder in ('router','steward'):
        role=templates['family_role_'+holder]
        assert tuple(by_id[ref]['body']['organization']['task'] for ref in role['body']['duties'])==ORDER[holder]
    assert templates['family_review']['kind']=='structure'
    assert not any(row['kind']=='family_duty' for row in templates.values())

    author,reader='store-author','store-reader'
    duty=payload(templates['family_duty_route'])
    duty['title']='独立路由职责'
    copy=ok('CreateTemplate',{'template':duty},actor=author)['template']
    own=ok('PublishTemplate',{'template_id':copy['template_id'],'release_note':'职责'},actor=author)['item']
    standalone=ok('InstallStoreTemplate',{'store_id':own['store_id']},actor=reader)['template']
    assert standalone['body']==copy['body']
    assert standalone['template_id']!=copy['template_id']

    role=payload(templates['family_role_router'])
    role['title']='带职责的 Router'
    role['body']['duties']=[copy['template_id']]
    role=ok('CreateTemplate',{'template':role},actor=author)['template']
    published=ok('PublishTemplate',{'template_id':role['template_id'],'release_note':'角色'},actor=author)['item']
    duty['body']['duty']['description']='发布后修改'
    ok('UpdateTemplate',{'template_id':copy['template_id'],'template':duty},actor=author)
    installed=ok('InstallStoreTemplate',{'store_id':published['store_id']},actor=reader)['template']
    ref,=installed['body']['duties']
    assert ref==standalone['template_id']
    child=ok('GetTemplate',{'template_id':ref},actor=reader)['template']
    assert child['created_by']==reader
    assert child['body']==copy['body']
    installed_again=ok('InstallStoreTemplate',{'store_id':published['store_id']},actor=reader)['template']
    assert installed_again['body']['duties']==[ref]
    bundled=ok('InstallStoreTemplate',{'store_id':published['store_id']},actor='store-admin')['template']
    bundled_ref,=bundled['body']['duties']
    assert bundled_ref not in {ref,copy['template_id']}
    assert ok('GetTemplate',{'template_id':bundled_ref},actor='store-admin')['template']['body']==copy['body']
    from_bundle=ok('InstallStoreTemplate',{'store_id':own['store_id']},actor='store-admin')['template']
    assert from_bundle['template_id']==bundled_ref


def test_shared_marketplace_duties_keep_their_exact_version_across_role_installs(lineage, users):
    templates=catalog()
    author, reader = 'store-author', 'store-reader'
    duty = payload(templates['family_duty_route'])
    source = ok('CreateTemplate',{'template':duty},actor=author)['template']
    duty_id = source['template_id']
    item_id = ok('PublishTemplate',{'template_id':duty_id},actor=author)['item']['store_id']
    role = payload(templates['family_role_router'])
    role['body']['duties'] = [duty_id]
    role_items = []
    for title in ('路由角色甲', '路由角色乙'):
        role['title'] = title
        first = ok('CreateTemplate',{'template':role},actor=author)['template']
        role_items.append(ok('PublishTemplate',{'template_id':first['template_id']},actor=author)['item']['store_id'])

    duty['title'] = '新版路由职责'
    ok('UpdateTemplate',{'template_id':duty_id,'template':duty},actor=author)
    current = ok('PublishTemplate',{'template_id':duty_id},actor=author)['item']
    direct = ok('InstallStoreTemplate',{'store_id':item_id},actor=reader)['template']
    first, second = (ok('InstallStoreTemplate',{'store_id':item},actor=reader)['template'] for item in role_items)
    older, = first['body']['duties']
    assert second['body']['duties']==[older]
    assert older!=direct['template_id']
    historical = ok('GetTemplate',{'template_id':older},actor=reader)['template']
    assert historical['store_status']['store_id']==item_id
    assert historical['store_status']['installed_version']<current['version']
    latest = ok('GetTemplateStoreItem',{'store_id':item_id},actor=reader)['item']
    assert latest['installed_template_id']==direct['template_id']
    assert ok('InstallStoreTemplate',{'store_id':item_id},actor=reader)['template']['template_id']==direct['template_id']


def test_message_handoff_projection_follows_the_effect_invocation_binding(lineage):
    from management_portal.society_service.templates import family_graph

    recipe = catalog()['family']['body']
    body, parent, roles = family_graph.generate(recipe,resolve_roles=True)
    router = next(role for role in family_roles.role_blocks(body,parent) if role['role']['key']=='router')
    route_duty, = family_roles.duties(body,router)
    route_id = next(row['id'] for row in route_duty['elements'] if row['key']=='route')
    route_wire = next(wire for wire in body['program']['wires'] if wire['id']==route_id)
    route_args = route_wire['config']['invoke_profiles']['effect']['arguments']
    steward = next(role for role in family_roles.role_blocks(body,parent) if role['role']['key']=='steward')
    scopes = [parent,router,steward,route_duty,*family_roles.duties(body,steward)]

    def handoff_edges():
        projection = family_graph.project_body(body,parent,roles,scopes)
        return {edge['key'] for edge in projection['body']['presentation']['interactions']}

    assert {'action:router:recruit','action:route_relay:recruit'} <= handoff_edges()
    route_args['steward'] = {'value':roles['router']}
    assert 'action:router:recruit' not in handoff_edges()
    assert 'action:route_relay:recruit' in handoff_edges()


def test_apply_review_and_reject_missing_handoff_before_creating_lineage_objects(lineage,charters):
    templates=catalog()
    member=resident(lineage,'Member')
    recipe=payload(templates['family'])
    steward=payload(templates['family_role_steward'])
    recruit=templates['family_duty_recruit']['template_id']
    steward['body']['duties'].remove(recruit)
    incomplete=ok('CreateTemplate',{'template':steward})['template']
    recipe['body']['role_templates']['steward']=incomplete['template_id']
    failed=run('GetTemplateCreatePreview',{'template':recipe})
    assert 'recruit' in str(failed.error)
    family=ok('Familize',{'lineage_id':lineage,'resident_ids':[member]})
    body=graph(lineage)
    parent=next(block for block in body['function_blocks'] if block['id']==family['family_id'])
    installed=next(duty for role in family_roles.role_blocks(body,parent) for duty in family_roles.duties(body,role)
                   if duty['duty']['parameters']['family_task']=='review')
    review=templates['family_review']['template_id']
    assert installed['template_id']==review
    args={'lineage_id':lineage,'template_id':review,'target':{'kind':'resident','resident_ids':[family['steward_resident_id']]}}
    assert run('GetTemplateApplyPreview',args).error
    ok('DeleteFunctionBlock',{'lineage_id':lineage,'function_block_id':installed['id']})
    before=graph(lineage)
    ok('GetTemplateApplyPreview',args)
    assert graph(lineage)==before
    applied=ok('ApplyTemplate',args)
    after=graph(lineage)
    replacement=next(row for row in after['function_blocks'] if row['id'] in applied['function_block_ids'])
    assert replacement['duty']['holder_id']==family['steward_resident_id']
    assert sum(row['key']=='member_done' for block in after['function_blocks'] for row in block['elements'])==1


def test_migration_keeps_existing_program_and_custom_guide(lineage):
    from management_portal.society_service.templates import family_graph
    recipe=catalog()['family']['body']
    body,family,_=family_graph.generate(recipe,resolve_roles=True)
    steward=next(role for role in family_roles.role_blocks(body,family) if role['role']['key']=='steward')
    duty=next(record for record in family_roles.duties(body,steward) if record['duty']['parameters']['family_task']=='queue')
    parameters=duty['duty']['parameters']
    parameters.pop('family_structure')
    parameters['source']=steward['role']['source'].copy()
    duty['template_id']=parameters['source']['template_id']
    duty['duty']['memory']['prompt']='用户已经修改的指南'
    program,nodes=deepcopy(body['program']),deepcopy(body['nodes'])
    prompt=parameters['prompt']
    upgrade(body)
    assert body['program']==program and body['nodes']==nodes
    assert duty['duty']['memory']['prompt']=='用户已经修改的指南' and parameters['prompt']==prompt
    assert duty['template_id']==catalog()['family_duty_queue']['template_id']
    after=deepcopy(body);upgrade(body);assert after==body


def test_organization_overrides_and_confirmed_dependency_removal(lineage,charters):
    templates=catalog()
    member=resident(lineage,'Worker')
    recipe=payload(templates['family'])
    recipe['body']['duty_parameters']={'route':{'goal':'共同输入','route_threshold':71},
                                      'review':{'review_interval_seconds':92000},
                                      'queue':{'queue_length_threshold':3}}
    source=ok('CreateTemplate',{'template':recipe})['template']
    selection={'kind':'selection','resident_ids':[member]}
    ok('GetTemplateApplyPreview',{'lineage_id':lineage,'template_id':source['template_id'],'target':selection})
    applied=ok('ApplyTemplate',{'lineage_id':lineage,'template_id':source['template_id'],'target':selection})
    body=graph(lineage)
    parent=next(block for block in body['function_blocks'] if block['id']==applied['function_block_ids'][0])
    assert [parent['family'][key] for key in ('goal','route_threshold','review_interval_seconds')]==['共同输入',71,92000]
    assert next(row['config']['queue_length_threshold'] for row in body['program']['components']
                if row['config'].get('event_type')=='resident.queue_pressure_exceeded')==3
    identity=templates['family_role_router']['template_id']
    refs=ok('GetTemplate',{'template_id':identity})['template']['referenced_by']
    ids={entry['template_id'] for entry in refs}
    assert ids=={templates['family']['template_id'],source['template_id']}
    assert run('DeleteTemplate',{'template_id':identity}).error
    ok('DeleteTemplate',{'template_id':identity,'confirmed_reference_ids':sorted(ids)})
    assert identity in str(run('GetTemplateApplyPreview',{'lineage_id':lineage,
        'template_id':source['template_id'],'target':selection}).error)
