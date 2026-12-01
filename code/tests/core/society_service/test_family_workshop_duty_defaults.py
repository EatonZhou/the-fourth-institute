"""v29 task classification: organization changes and forwarded notices differ.

:module: platform.core
"""
import pytest
from tests.support.family_familize_test_support import charters, future_creation_store, lineage  # noqa: F401
from management_portal.society_service.family import facade as family_facade, tasks as family_tasks
from management_portal.society_service.templates import role_recipes


def test_steward_defaults_have_separate_info_forward_contract(lineage):
    duties={row['key']:row for row in role_recipes.duties(role_recipes.definition('steward'))}
    assert set(duties)=={'queue','summary','review','organization','info_forward','recruit','route_review','recovery','quota'}
    assert duties['info_forward']['title']=='门面收到告知时，判断它与哪些成员有关，只向这些成员定向转告'
    assert '名册' in duties['organization']['guide']
    assert '背景' not in duties['organization']['title']


def test_customized_steward_source_adds_info_without_replacing_organization_text(lineage):
    from copy import deepcopy
    from management_portal.society_service.templates.persistence import get_persisted

    body = role_recipes.definition('steward')
    duties = {row['key']: row for row in role_recipes.duties(body)}
    organization = duties['organization']['template_id']
    info = duties['info_forward']['template_id']
    customized = deepcopy(get_persisted(organization))
    customized['body']['duty']['description'] = '我的初始化职责'
    customized['body']['duty']['memory']['prompt'] = '自定义组织指南'
    body['duty_snapshots'] = {organization: customized}
    body['duties'].remove(info)
    before = role_recipes.duties(body)
    body['duties'].append(info)
    after = role_recipes.duties(body)
    assert after[:-1] == before
    assert after[-1] == duties['info_forward']
    organization_duty = next(d for d in after if d['key'] == 'organization')
    assert organization_duty['title'] == '我的初始化职责'
    assert organization_duty['guide'] == '自定义组织指南'


@pytest.mark.parametrize('trigger',[None,'unknown','route'])
def test_steward_delivery_rejects_missing_or_wrong_duty_before_delivery(monkeypatch,trigger):
    from management_portal.society_service.resident import record_domain as resident_record_domain
    monkeypatch.setattr(resident_record_domain,'find_resident',lambda _:None)
    with pytest.raises(ValueError,match='task_trigger'):
        family_facade.tell_steward('resident_'+'1'*12,'resident_'+'2'*12,'actor','note',**({'task_trigger':trigger} if trigger else {}))


def test_forwarded_info_explicitly_selects_info_forward_and_preserves_identity(monkeypatch):
    calls=[]
    monkeypatch.setattr(family_facade,'family_steward_id',lambda _:'resident_'+'2'*12)
    monkeypatch.setattr(family_facade,'tell_steward',lambda *a,**kw:calls.append((a,kw)) or {})
    facade={'resident_id':'resident_'+'1'*12};message={'message_id':'msg_'+'3'*32,'content_parts':[{'type':'text','text':'Release时间改为周五'}]}
    family_facade.forward_info(facade,message,'author')
    args,options=calls[0]
    assert options['task_trigger']=='info_forward'
    assert options['task_facts']['content']=='Release时间改为周五'
    assert options['message_id']==family_facade.info_forward_message_id(facade['resident_id'],message['message_id'])
    assert args[:3]==(facade['resident_id'],'resident_'+'2'*12,'author')


def test_family_organization_projection_has_its_own_duties_without_changing_execution(lineage,charters):
    from copy import deepcopy
    from tests.support.isa_test_support import ok
    from management_portal.society_service.templates import family_graph
    from management_portal.society_service.family import roles as family_roles
    source=next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key')=='family')
    body,parent,roles=family_graph.generate(source['body'],resolve_roles=True)
    scopes=[parent,*family_roles.organization_duties(body,parent),*family_roles.role_blocks(body,parent)]
    for role in family_roles.role_blocks(body,parent):scopes.extend(family_roles.duties(body,role))
    before=deepcopy(body)
    projection=family_graph.project_body(body,parent,roles,scopes,source=source)
    assert body==before
    meta=projection['body']['presentation']
    assert {d['key'] for d in meta['organization']['duties']}=={'summary_registration','role_intake_assurance'}
    summary = next(d for d in meta['organization']['duties'] if d['key']=='summary_registration')
    assert summary['members']
    assert all(meta['owners'][key]=='facade_resident' for key in summary['members'])
    assert all(d['trigger'] for r in meta['residents'].values() for d in r['duties'])
    steward=next(t for t in ok('ListTemplates')['templates'] if t.get('builtin_key')=='family_role_steward')
    assert len(steward['body']['duties'])==9


def test_builtin_duty_and_content_groups_are_consistent(lineage):
    from tests.support.isa_test_support import ok
    from management_portal.society_service.templates.marketplace import group_for
    rows={t['builtin_key']:t for t in ok('ListTemplates')['templates'] if t.get('builtin_key')}
    assert group_for(rows['agent_loop'])=='organization'
    for key in ('progress_check','scheduled_work','fixed_reminder'):
        assert group_for(rows[key])=='duty'
        assert rows[key]['body']['duty']['description']
    assert next(p for p in rows['scheduled_work']['parameters'] if p['name']=='calendar_time')['type']=='time'
    from management_portal.society_service.templates.values import normalize_parameters
    assert normalize_parameters([{'name':'at','type':'time','default':'21:30'}])[0]['default']=='21:30'
    with pytest.raises(ValueError):normalize_parameters([{'name':'at','type':'time','default':'24:00'}])


def test_existing_family_reconciliation_preserves_guides_ids_and_withdrawal(lineage,charters):
    from copy import deepcopy
    from tests.support.isa_test_support import ok
    from tests.support.family_familize_test_support import resident, graph
    from management_portal.society_service.lineage import graph_edits as lineage_graph_edits; from management_portal.society_service.family import roles as family_roles
    from management_portal.society_service.templates import familize
    family=ok('Familize',{'lineage_id':lineage,'resident_ids':[resident(lineage,'Migration member')]})
    def customize_guide(body):
        parent=next(b for b in body['function_blocks'] if b['id']==family['function_block_id'])
        role=next(r for r in family_roles.role_blocks(body,parent) if r['role']['key']=='steward')
        org=next(d for d in family_roles.duties(body,role) if d['duty']['parameters']['family_task']=='organization')
        org['duty']['memory']['prompt']='保留我的初始化交接指南'
        org['duty']['parameters']['prompt']='自定义交接 ${facts} ${guide_path} ${guide_version}'
    lineage_graph_edits.commit_lineage_edit(lineage,'sample_admin',customize_guide,reason='Customize organization guide')
    before=graph(lineage);ids={n['id'] for n in before['nodes']};program=deepcopy(before['program'])
    familize.sync_generated_structure(lineage)
    after=graph(lineage);parent=next(b for b in after['function_blocks'] if b['id']==family['function_block_id'])
    assert after['program']==program
    assert {n['id'] for n in after['nodes']}==ids
    configured=family_tasks.configured(after,parent)
    assert configured['organization']['guide']=='保留我的初始化交接指南'
    assert configured['organization']['prompt'].startswith('自定义交接')
    assert 'info_forward' in configured
    steward=next(r for r in family_roles.role_blocks(after,parent) if r['role']['key']=='steward')
    identity=steward['role']['duties']['info_forward']
    ok('DeleteFunctionBlock',{'lineage_id':lineage,'function_block_id':identity})
    familize.sync_generated_structure(lineage)
    final=graph(lineage);parent=next(b for b in final['function_blocks'] if b['id']==family['function_block_id'])
    assert 'info_forward' not in family_tasks.configured(final,parent)
