"""An independently owned review keeps Family runtime gates and shared events.

:module: lineage.family
"""
from copy import deepcopy
from types import SimpleNamespace
import pytest

from management_portal.society_service.family import familize as family_familize, review_duty as family_review_duty, tasks as family_tasks
from management_portal.society_service.templates import familize
from management_portal.society_service.family.definition import family_elements
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.family_familize_test_support import charters, future_creation_store, lineage, graph, resident
from tests.support.family_activity_review_test_support import team, configured_family


def template():
    rows = ok('ListTemplates')['templates']
    role = next(t for t in rows if t.get('builtin_key') == 'family_role_steward')
    source = {'template_id':role['template_id'],'version':role['version'],'duty_key':'review'}
    existing = next((t for t in rows if t['body'].get('source_duty') == source), None)
    if existing:
        return existing
    entry = next(e for e in role['body']['duties'] if e['key'] == 'review')
    return ok('CreateTemplate', {'template':{'kind':'structure','title':entry['title'],'targets':['resident'],
              'parameters':entry['parameters'], 'body':{**entry['body'], 'source_duty':source}}})['template']


def install(lid, steward, tid=None, *, preview=False, **options):
    return ok('GetTemplateApplyPreview' if preview else 'ApplyTemplate', {'lineage_id': lid, 'template_id': tid or template()['template_id'],
              'target': {'kind': 'resident', 'resident_ids': [steward]}, **options})


def remove_builtin_review(lid, steward):
    from tests.support.family_tasks_test_support import _task_duty
    body = graph(lid)
    family = next(b for b in body['function_blocks'] if b.get('family', {}).get('steward') == steward)
    duty = _task_duty(body, family, 'review')
    # The present Family already owns this Duty; removal is a real lifecycle
    # operation, not a second installation silently overwriting it.
    refused = run('ApplyTemplate', {'lineage_id': lid, 'template_id': template()['template_id'],
        'target': {'kind': 'resident', 'resident_ids': [steward]}})
    assert refused.error and graph(lid) == body
    ok('DeleteFunctionBlock', {'lineage_id': lid, 'function_block_id': duty['id']})


def parent(lid, fid):
    body = graph(lid)
    return body, next(b for b in body['function_blocks'] if fid in (b["id"], b.get("family", {}).get("resource_id")))


def test_review_lifecycle_preserves_shared_structure_and_never_resurrects(lineage, charters):
    member = resident(lineage, 'Member')
    f = ok('Familize', {'lineage_id': lineage, 'resident_ids': [member]})
    body, family = parent(lineage, f['family_id'])
    shared = {e['key']: e['id'] for e in family_elements(body, family) if e.get('key') in {'member_done', 'check_summary', 'router'}}
    remove_builtin_review(lineage, f['steward_resident_id'])
    body, family = parent(lineage, f['family_id'])
    original = deepcopy(body)
    other_duties = {b['id'] for b in body['function_blocks'] if b.get('duty', {}).get('holder_id') == f['steward_resident_id']}
    install(lineage, f['steward_resident_id'], preview=True)
    assert graph(lineage) == original
    bid = install(lineage, f['steward_resident_id'])['function_block_ids'][0]
    body, family = parent(lineage, f['family_id'])
    duty = family_review_duty.find(body, family)
    assert duty['id'] == bid
    steward_role_id = family['family']['role_bindings']['steward']
    steward = next(b['role'] for b in body['function_blocks'] if b['id'] == steward_role_id)
    assert steward['duties']['review'] == bid
    assert duty['duty']['parameters']['standalone_arguments'] is True
    assert {e['key']: e['id'] for e in family_elements(body, family) if e.get('key') in shared} == shared
    assert not any(e.get('key') in family_review_duty.ELEMENT_KEYS for e in family['elements'])
    assert duty['elements'] == []
    assert run('ApplyTemplate', {'lineage_id': lineage, 'template_id': template()['template_id'],
               'target': {'kind': 'resident', 'resident_ids': [f['steward_resident_id']]}}).error
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': f['family_id'], 'remove_member_ids': [member]})
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': f['family_id'], 'add_member_ids': [member]})
    body, family = parent(lineage, f['family_id'])
    duty = family_review_duty.find(body, family)
    assert duty['elements'] == []
    removed = {e['id'] for e in duty['elements']}
    ok('DeleteFunctionBlock', {'lineage_id': lineage, 'function_block_id': bid})
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': f['family_id'], 'goal': 'Edited after removal'})
    body, family = parent(lineage, f['family_id'])
    steward = next(b['role'] for b in body['function_blocks'] if b['id'] == steward_role_id)
    assert steward['duties']['review'] == bid
    assert all(b['id'] != bid for b in body['function_blocks'])
    assert family_review_duty.find(body, family) is None
    assert not removed & {i['id'] for k in ('components', 'wires') for i in body['program'][k]}
    assert 'review' not in family_tasks.configured(body, family)
    assert not any(e.get('key') == 'notify_periodic_review_task' for e in family_elements(body, family))
    assert 'summary' in family_tasks.configured(body, family)
    assert install(lineage, f['steward_resident_id'])['function_block_ids'][0] != bid
    body, family = parent(lineage, f['family_id'])
    current_review = family_review_duty.find(body, family)['id']
    assert {b['id'] for b in body['function_blocks'] if b.get('duty', {}).get('holder_id') == f['steward_resident_id']} == other_duties | {current_review}
    ok('Unfamilize', {'lineage_id': lineage, 'family_id': f['family_id']})
    assert not any(c['kind'] == 'effect' and 'MaintainFamilyReview' in c['config'].get('script', '') for c in graph(lineage)['program']['components'])


def test_saved_review_template_rebinds_to_another_family(lineage, charters, monkeypatch):
    families = [ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, name)]}) for name in ('First', 'Second')]
    for f in families:
        remove_builtin_review(lineage, f['steward_resident_id'])
    bid = install(lineage, families[0]['steward_resident_id'])['function_block_ids'][0]
    saved = ok('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [bid]}})['template']
    assert saved['kind'] == 'structure'
    assert saved['body']['organization']['holder'] == 'steward'
    assert saved['body']['organization']['bindings'] == []
    assert families[0]['family_id'] not in str(saved['body'])
    item = ok('PublishTemplate', {'template_id': saved['template_id']})['item']
    assert item['group'] == 'duty'
    installed = ok('InstallStoreTemplate', {'store_id': item['store_id']})['template']
    install(lineage, families[1]['steward_resident_id'], installed['template_id'])
    body, block = parent(lineage, families[1]['family_id'])
    duty = family_review_duty.find(body, block)
    assert duty['elements'] == []
    assert 'review' in family_tasks.configured(body,block)


def test_owned_review_effect_retains_scoped_facade_identity(team):
    from management_portal.hatg.contracts import InstructionContext
    from management_portal.society_service.lineage.program_effect_execution import _family_note_context
    t = team
    remove_builtin_review(t.body['lineage_id'], t.family['steward'])
    install(t.body['lineage_id'], t.family['steward'])
    body, block = parent(t.body['lineage_id'], t.block['id'])
    duty = family_review_duty.find(body, block)
    assert duty["elements"] == []
    router_effect = next(e["id"] for e in family_elements(body, block) if e.get("key") == "router")
    context = InstructionContext(caller="resident_eeeeeeeeeeee", entry="lineage")
    args = {"lineage_id": body["lineage_id"], "key": f"family.{block['id']}.review"}
    assert _family_note_context(body, router_effect, "UpdateSharedState", args, context,
               lineage_id=body["lineage_id"], event=SimpleNamespace(type="time.reached", payload={},
               subject_resident_id="")).caller == context.caller


@pytest.mark.parametrize("standalone", [False, True])
def test_review_capture_preserves_effective_source_and_authority(lineage, charters, standalone, monkeypatch):
    first, second = [ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, name)]})
                     for name in ('Capture source', 'Capture destination')]
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': first['family_id'],
                        'review_interval_seconds': 900})
    if standalone:
        remove_builtin_review(lineage, first['steward_resident_id'])
        install(lineage, first['steward_resident_id'], parameters={'review_interval_seconds': 1200})
    body, family = parent(lineage, first['family_id'])
    from tests.support.family_tasks_test_support import _task_duty
    duty = _task_duty(body, family, 'review')
    saved = ok('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [duty['id']]}})['template']
    assert saved['created_by'] == ACTOR
    expected_interval = 1200 if standalone else 900
    assert next(s['default'] for s in saved['parameters'] if s['name'] == 'review_interval_seconds') == expected_interval
    assert saved['body']['organization'] == duty['duty']['parameters']['family_structure']['organization']
    assert saved['body']['components'] == duty['duty']['parameters']['family_structure']['components']
    assert saved['body']['wires'] == duty['duty']['parameters']['family_structure']['wires']
    assert saved['body']['duty']['memory'] == duty['duty']['memory']
    assert all(identity not in str(saved['body']) for identity in
               [lineage, first['family_id'], first['steward_resident_id'], duty['id'], *[e['id'] for e in duty['elements']]])
    from tests.support.permission_test_support import enable
    with monkeypatch.context() as context:
        denied = enable(context)
        denied.users("other-user")
        denied.deny("other-user", "@portal", "PublishTemplate")
        assert run('PublishTemplate', {'template_id': saved['template_id']}, actor='other-user').error
    item = ok('PublishTemplate', {'template_id': saved['template_id']})['item']
    installed = ok('InstallStoreTemplate', {'store_id': item['store_id']})['template']
    remove_builtin_review(lineage, second['steward_resident_id'])
    before = graph(lineage)
    assert run('ApplyTemplate', {'lineage_id': lineage, 'template_id': installed['template_id'],
        'target': {'kind': 'resident', 'resident_ids': [second['router_resident_id']]}}).error
    assert graph(lineage) == before
    install(lineage, second['steward_resident_id'], installed['template_id'])
    rebound, family = parent(lineage, second['family_id'])
    child = family_review_duty.find(rebound, family)
    assert child['elements'] == []
    from management_portal.society_service.state_store import get_lineage_data_store
    with get_lineage_data_store().database.read() as c:
        policy = c.execute("SELECT policy_enabled AS enabled,policy_review_seconds AS review_seconds FROM families WHERE family_id=%s",
                           (family['id'],)).fetchone()
    assert 'review' in policy['enabled'] and policy['review_seconds'] == expected_interval
    ok('UpdateTemplate', {'template_id': installed['template_id'], 'title': 'Source changed'})
    captured = ok('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [child['id']]}})['template']
    # Editing the library copy must not invalidate the installed version.
    assert captured['body']['components'] == saved['body']['components']
    assert captured['body']['wires'] == saved['body']['wires']


def test_review_capture_refuses_manual_timer_edit(lineage, charters):
    f = ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, 'Member')]})
    body, family = parent(lineage, f['family_id'])
    from tests.support.family_tasks_test_support import _task_duty
    duty = _task_duty(body, family, 'review')
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'function_block_id': duty['id'],
        'operations': [{'op': 'create', 'kind': 'component', 'value': {'kind':'event_source','title':'Manual timer',
        'config':{'event_type':'time.reached','schedule_mode':'recurring','recurrence_kind':'interval',
                  'interval_seconds':987}}}]}, version=body['revision'])
    before = graph(lineage)
    refused = run('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [duty['id']]}})
    assert refused.error
    assert graph(lineage) == before


@pytest.mark.parametrize('damage', ['missing', 'duplicate', 'holder', 'literal'])
def test_review_capture_refuses_nonportable_graph(lineage, charters, damage):
    from management_portal.society_service.templates.duty_capture import capture
    from management_portal.society_service.templates.registry import TemplateError
    f = ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, 'Member')]})
    body, family = parent(lineage, f['family_id'])
    from tests.support.family_tasks_test_support import _task_duty
    duty = _task_duty(body, family, 'review')
    if damage == 'missing':
        duty['elements'].append({'kind':'component','id':'effect_000000000001','key':'missing'})
    elif damage == 'duplicate':
        element = next(e for e in family_elements(body, family) if e["key"] == "router")
        duty["elements"].extend([deepcopy(element), deepcopy(element)])
    elif damage == 'holder':
        duty['duty']['holder_id'] = f['router_resident_id']
    else:
        duty['duty']['memory']['prompt'] += ' ' + f['family_id']
    with pytest.raises(TemplateError):
        capture(body, duty)
