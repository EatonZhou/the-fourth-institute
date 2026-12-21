"""Organization-relative duties are embedded in independently versioned role and store snapshots.

:module: lineage.family
"""
from copy import deepcopy

from management_portal.society_service.family import roles as family_roles
from management_portal.society_service.templates import store
from management_portal.society_service.templates.family_duty_sources import ORDER
from tests.support.isa_test_support import ok, run
from tests.support.family_familize_test_support import charters, future_creation_store, lineage, graph, resident
from tests.support.template_store_test_support import permissions, users


def catalog():
    return {row['builtin_key']:row for row in ok('ListTemplates')['templates'] if row['builtin_key']}


def payload(row):
    return {key:deepcopy(row[key]) for key in store.CONTENT}


def pin(role, key, actor):
    item = next(d for d in role['body']['duties'] if d['key'] == key)
    body = {**item['body'], 'source_duty':{'template_id':role['template_id'], 'duty_key':key, 'version':role['version']}}
    return ok('CreateTemplate', {'template':{'kind':'structure','targets':['resident'],'title':item['title'],
                                             'parameters':item['parameters'], 'body':body}}, actor=actor)['template']


def test_ordered_embedded_duties_and_independent_marketplace_snapshots(lineage, users):
    templates = catalog()
    assert not any(key.startswith('family_duty_') or key == 'family_review' for key in templates)
    for holder in ('router','steward'):
        assert tuple(d['key'] for d in templates['family_role_'+holder]['body']['duties']) == ORDER[holder]

    author, reader = 'store-author', 'store-reader'
    role = ok('CreateTemplate', {'template':payload(templates['family_role_router'])}, actor=author)['template']
    role_item = ok('PublishTemplate', {'template_id':role['template_id']}, actor=author)['item']
    pinned = pin(role, 'route', author)
    edit = deepcopy(pinned['body'])
    edit['duty']['description'] = '独立修改'
    ok('UpdateTemplate', {'template_id':pinned['template_id'], 'template':{'body':edit}}, actor=author)
    pin_item = ok('PublishTemplate', {'template_id':pinned['template_id']}, actor=author)['item']
    installed_role = ok('InstallStoreTemplate', {'store_id':role_item['store_id']}, actor=reader)['template']
    assert installed_role['body'] == role['body']
    again = ok('InstallStoreTemplate', {'store_id':role_item['store_id']}, actor=reader)['template']
    assert again['template_id'] == installed_role['template_id']
    installed_pin = ok('InstallStoreTemplate', {'store_id':pin_item['store_id']}, actor=reader)['template']
    assert installed_pin['body'] == edit
    assert installed_pin['created_by'] == reader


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
    steward['body']['duties'] = [d for d in steward['body']['duties'] if d['key'] != 'recruit']
    incomplete=ok('CreateTemplate',{'template':steward})['template']
    recipe['body']['role_templates']['steward']=incomplete['template_id']
    failed=run('GetTemplateCreatePreview',{'template':recipe})
    assert 'recruit' in str(failed.error)
    family=ok('Familize',{'lineage_id':lineage,'resident_ids':[member]})
    body=graph(lineage)
    parent=next(block for block in body['function_blocks'] if block['id']==family['function_block_id'])
    installed=next(duty for role in family_roles.role_blocks(body,parent) for duty in family_roles.duties(body,role)
                   if duty['duty']['parameters']['family_task']=='review')
    from tests.support.isa_test_support import ACTOR
    role = templates['family_role_steward']
    assert installed['template_id'] == role['template_id']
    assert installed['duty']['parameters']['source']['duty_key'] == 'review'
    review = pin(role, 'review', ACTOR)['template_id']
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
    assert replacement['elements'] == []
    assert not any(row['key'] == 'member_done' for block in after['function_blocks'] for row in block['elements'])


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
    from management_portal.society_service.state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as conn:
        policy = conn.execute('SELECT policy_enabled AS enabled,policy_queue_threshold AS queue_threshold,policy_review_seconds AS review_seconds FROM families WHERE family_id=%s',
                              (parent['id'],)).fetchone()
    assert {'queue', 'review'} <= set(policy['enabled'])
    assert (policy['queue_threshold'], policy['review_seconds']) == (3, 92000)
    identity=templates['family_role_router']['template_id']
    refs=ok('GetTemplate',{'template_id':identity})['template']['referenced_by']
    ids={entry['template_id'] for entry in refs}
    assert ids=={templates['family']['template_id'],source['template_id']}
    assert run('DeleteTemplate',{'template_id':identity}).error
    ok('DeleteTemplate',{'template_id':identity,'confirmed_reference_ids':sorted(ids)})
    # Deleting the editable head cannot invalidate a saved Family revision.
    ok('GetTemplateApplyPreview',{'lineage_id':lineage,
        'template_id':source['template_id'],'target':selection})


def test_pinned_family_across_edits_publication_deletion_and_install(lineage, charters):
    recipes = catalog()
    role = ok("CreateTemplate", {"template":payload(recipes["family_role_router"])})["template"]
    rid = role["template_id"]
    spec = payload(recipes["family"])
    spec["body"]["role_templates"]["router"] = rid
    family = ok("CreateTemplate", {"template":spec})["template"]
    fid = family["template_id"]
    item = ok("PublishTemplate", {"template_id":fid})["item"]
    assert item["dependency_versions"]["router"] == 1
    edit = deepcopy(role["body"])
    edit["duties"][0]["title"] = "new title"
    ok("UpdateTemplate", {"template_id":rid, "body":edit}, version=1)
    assert run("UpdateTemplate", {"template_id":rid, "title":"stale"}, version=1).error["code"] == "instruction.version_conflict"
    assert ok("GetTemplate", {"template_id":rid, "version":1})["template"]["body"] == role["body"]
    assert ok("GetTemplate", {"template_id":fid})["template"]["dependency_versions"]["router"] == 1
    updated = ok("UpdateTemplate", {"template_id":fid, "refresh_dependencies":True})["template"]
    assert updated["dependency_versions"]["router"] == 2
    assert item["content_hash"] == updated["saved_versions"][1]["content_hash"]
    assert item["content_hash"] != updated["saved_versions"][0]["content_hash"]
    assert [x["version"] for x in updated["saved_versions"]] == [2, 1]
    assert ok("GetTemplate", {"template_id":fid, "version":1})["template"]["dependency_versions"]["router"] == 1
    ok("DeleteTemplate", {"template_id":rid, "confirmed_reference_ids":[fid]})
    installed = ok("InstallStoreTemplate", {"store_id":item["store_id"]})["template"]
    assert not installed["store_status"]["locally_modified"]
    assert installed["dependency_versions"]["router"] == 1
    latest = ok("PublishTemplate", {"template_id":fid})["item"]
    assert latest["dependency_versions"]["router"] == 2
    old = ok("GetTemplateStoreItem", {"store_id":item["store_id"], "version":1})["item"]
    assert old["dependency_versions"]["router"] == 1
    target = {"kind":"resident", "resident_ids":[resident(lineage, "worker")]}
    args = {"template_id":installed["template_id"],"lineage_id":lineage,"target":target}
    ok("GetTemplateApplyPreview", args)
    ok("GetTemplateApplyPreview", {**args,"template_id":fid,"template_version":1})
    applied = ok("ApplyTemplate", args)
    from management_portal.society_service.state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as c:
        rows = c.execute("SELECT * FROM template_instances WHERE template_id=%s",
                         (installed["template_id"],)).fetchall()
        instance, = rows
        assert instance["root_function_block_id"] == applied["function_block_id"]
        assert instance["template_version"] == 1
        assert c.execute("SELECT count(*) AS n FROM template_instance_elements WHERE instance_id=%s",
                         (instance["instance_id"],)).fetchone()["n"] > 3
        assert c.execute("SELECT role_json->'source'->>'version' AS v FROM function_blocks "
                         "WHERE template_id=%s AND role_json IS NOT NULL",(rid,)).fetchone()["v"] == "1"
