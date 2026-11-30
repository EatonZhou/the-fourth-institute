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
    return next(t for t in ok('ListTemplates', {})['templates'] if t.get('builtin_key') == 'family_review')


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
    return body, next(b for b in body['function_blocks'] if b['id'] == fid)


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
    effect = next(e['id'] for e in duty['elements'] if e.get('key') == 'notify_periodic_review_task')
    assert family_familize.component_family(body, effect)['id'] == family['id']
    assert run('ApplyTemplate', {'lineage_id': lineage, 'template_id': template()['template_id'],
               'target': {'kind': 'resident', 'resident_ids': [f['steward_resident_id']]}}).error
    timer = next(e['id'] for e in duty['elements'] if e.get('key') == 'periodic_review')
    config = deepcopy(next(c['config'] for c in body['program']['components'] if c['id'] == timer))
    config['interval_seconds'] = 900
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'function_block_id': bid,
        'operations': [{'op': 'update', 'kind': 'component', 'id': timer, 'changes': {'config': config}}]}, version=body['revision'])
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': f['family_id'], 'remove_member_ids': [member]})
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': f['family_id'], 'add_member_ids': [member]})
    body, family = parent(lineage, f['family_id'])
    duty = family_review_duty.find(body, family)
    assert next(c for c in body['program']['components'] if c['id'] == timer)['config']['interval_seconds'] == 900
    assert sum(e.get('key') == 'record_review_activity' for e in duty['elements']) == 1
    assert all(e['id'] in {w['id'] for w in body['program']['wires']} for e in duty['elements'] if e['kind'] == 'wire')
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
    assert any(e.get('key') == 'check_summary' for e in family_elements(body, family))
    assert install(lineage, f['steward_resident_id'])['function_block_ids'][0] != bid
    body, family = parent(lineage, f['family_id'])
    current_review = family_review_duty.find(body, family)['id']
    assert {b['id'] for b in body['function_blocks'] if b.get('duty', {}).get('holder_id') == f['steward_resident_id']} == other_duties | {current_review}
    ok('Unfamilize', {'lineage_id': lineage, 'family_id': f['family_id']})
    assert not any(c['kind'] == 'effect' and 'MaintainFamilyReview' in c['config'].get('script', '') for c in graph(lineage)['program']['components'])


def test_saved_review_template_rebinds_to_another_family(lineage, charters):
    families = [ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, name)]}) for name in ('First', 'Second')]
    for f in families:
        remove_builtin_review(lineage, f['steward_resident_id'])
    bid = install(lineage, families[0]['steward_resident_id'])['function_block_ids'][0]
    saved = ok('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [bid]}})['template']
    assert saved['kind'] == 'structure'
    assert saved['body']['organization']['holder'] == 'steward'
    assert saved['body']['organization']['bindings']
    assert families[0]['family_id'] not in str(saved['body'])
    item = ok('PublishTemplate', {'template_id': saved['template_id']})['item']
    assert item['group'] == 'duty'
    installed = ok('InstallStoreTemplate', {'store_id': item['store_id']})['template']
    install(lineage, families[1]['steward_resident_id'], installed['template_id'])
    body, block = parent(lineage, families[1]['family_id'])
    duty = family_review_duty.find(body, block)
    owned = {e['id'] for e in duty['elements']}
    wires = [w for w in body['program']['wires'] if w['id'] in owned]
    assert all(w['config']['invoke_profiles']['effect']['arguments']['review_key']['value'] == f"family.{block['id']}.review" for w in wires)
    # Editing an owned wire must not be undone by roster/startup reconciliation.
    activity = next(e['id'] for e in duty['elements'] if e.get('key') == 'record_review_activity')
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'function_block_id': duty['id'],
       'operations': [{'op': 'delete', 'kind': 'wire', 'id': activity}]}, version=body['revision'])
    familize.sync_generated_structure(lineage)
    assert activity not in {w['id'] for w in graph(lineage)['program']['wires']}
    assert run('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [duty['id']]}}).error


def test_independent_review_keeps_activity_idle_and_replay_gates(team, monkeypatch):
    from management_portal.society_service.family import review as family_review
    t = team
    remove_builtin_review(t.body['lineage_id'], t.family['steward'])
    install(t.body['lineage_id'], t.family['steward'])
    assert t.check()['status'] == 'unchanged'
    assert t.check(t.completed(1))['status'] == 'recorded'
    t.runtime['work_state'] = 'running'
    assert t.check()['status'] == 'busy'
    t.runtime['work_state'] = 'idle'
    sent = t.check()
    assert sent['status'] == 'requested'
    assert t.repo.message(t.family['steward'], sent['message_id'])['author_id'] == t.family['facade']
    assert t.check()['status'] == 'unchanged'


def test_owned_review_effect_retains_scoped_facade_identity(team):
    from management_portal.hatg.contracts import InstructionContext
    from management_portal.society_service.lineage.program_effect_execution import _family_note_context
    t = team
    remove_builtin_review(t.body['lineage_id'], t.family['steward'])
    install(t.body['lineage_id'], t.family['steward'])
    body, block = parent(t.body['lineage_id'], t.block['id'])
    duty = family_review_duty.find(body, block)
    eid = next(e['id'] for e in duty['elements'] if e.get('key') == 'notify_periodic_review_task')
    context = InstructionContext(caller='resident_eeeeeeeeeeee', entry='lineage')
    args = {'lineage_id': body['lineage_id'], 'key': f"family.{block['id']}.review"}
    assert _family_note_context(body, eid, 'GetSharedState', args, context,
               lineage_id=body['lineage_id'], event=SimpleNamespace(type='time.reached', payload={}, subject_resident_id='')).caller == t.family['facade']
    assert _family_note_context(body, eid, 'GetSharedState', {**args, 'key': 'family.fbi_000000000000.review'}, context,
               lineage_id=body['lineage_id'], event=SimpleNamespace(type='time.reached', payload={}, subject_resident_id='')).caller == context.caller


def test_removal_and_reinstall_resume_accepted_review_without_duplicate(team, monkeypatch):
    from management_portal.society_service.family import review as family_review
    t = team
    lid = t.body['lineage_id']
    remove_builtin_review(lid, t.family['steward'])
    bid = install(lid, t.family['steward'])['function_block_ids'][0]
    t.check(t.completed(1))
    accepted = []
    def interrupted(name, args, value):
        if name == 'DeliverMessage':
            accepted.append(value)
            raise OSError('after admission')
    t.after = interrupted
    with pytest.raises(OSError):
        t.check()
    mid = accepted[0]['message_id']
    original = deepcopy(t.repo.message(t.family['steward'], mid))
    ok('DeleteFunctionBlock', {'lineage_id': lid, 'function_block_id': bid})
    familize.sync_generated_structure(lid)
    assert t.check()['status'] == 'disabled'
    install(lid, t.family['steward'])
    t.after = lambda *a: None
    assert t.check()['message_id'] == mid
    assert t.repo.message(t.family['steward'], mid) == original
    assert t.check()['status'] == 'unchanged'


@pytest.mark.parametrize("standalone", [False, True])
def test_review_capture_preserves_effective_source_and_authority(lineage, charters, standalone):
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
    timer = next(e['id'] for e in child['elements'] if e['key'] == 'periodic_review')
    assert next(c for c in rebound['program']['components'] if c['id'] == timer)['config']['interval_seconds'] == expected_interval
    owned = {e['id'] for e in child['elements']}
    for wire in rebound['program']['wires']:
        if wire['id'] in owned:
            args = wire['config']['invoke_profiles']['effect']['arguments']
            assert args['review_key']['value'] == f"family.{family['id']}.review"
    ok('UpdateTemplate', {'template_id': installed['template_id'], 'title': 'Source changed'})
    assert run('CreateTemplate', {'from_selection': {'lineage_id': lineage, 'element_ids': [child['id']]}}).error


def test_review_capture_refuses_manual_timer_edit(lineage, charters):
    f = ok('Familize', {'lineage_id': lineage, 'resident_ids': [resident(lineage, 'Member')]})
    body, family = parent(lineage, f['family_id'])
    from tests.support.family_tasks_test_support import _task_duty
    duty = _task_duty(body, family, 'review')
    timer = next(e['id'] for e in duty['elements'] if e['key'] == 'periodic_review')
    config = deepcopy(next(c['config'] for c in body['program']['components'] if c['id'] == timer))
    config['interval_seconds'] = 987
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'function_block_id': duty['id'],
        'operations': [{'op': 'update', 'kind': 'component', 'id': timer, 'changes': {'config': config}}]}, version=body['revision'])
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
        owned = {e['id'] for e in duty['elements']}
        body['program']['components'] = [c for c in body['program']['components'] if c['id'] not in owned]
    elif damage == 'duplicate':
        duty['elements'].append(deepcopy(duty['elements'][0]))
    elif damage == 'holder':
        duty['duty']['holder_id'] = f['router_resident_id']
    else:
        duty['duty']['memory']['prompt'] += ' ' + f['family_id']
    with pytest.raises(TemplateError):
        capture(body, duty)
