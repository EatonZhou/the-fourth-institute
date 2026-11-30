"""Shared test fixtures for family activity review."""

from copy import deepcopy
from types import SimpleNamespace
import pytest
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain, intake_domain as resident_intake_domain
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
from tests.support.isa_test_support import ACTOR, run
from tests.support.family_tasks_test_support import configured_family


@pytest.fixture
def team(configured_family, monkeypatch):
    """Run installed review Effects against the real ISA and SharedState store.

    Only execution runtime facts are controlled; messages, cursors, admission,
    envelopes and compare-and-set writes use their production owners.
    """
    import uuid
    from management_portal.society_service.family import definition as family_definition; from management_portal.society_service.resident import protocol as resident_protocol
    from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse
    from tests.support.family_familize_test_support import graph
    from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', deliver_resident_message_content)
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    body, block = configured_family
    repo = resident_conversation_stream.get_repository()
    f = block['family']
    key = f"family.{block['id']}.review"
    t = SimpleNamespace(body=body, block=block, family=f, repo=repo,
        runtime={'work_state': 'idle', 'queued_count': 0, 'intake_state': 'open'},
        before=lambda *a: None, after=lambda *a: None, calls=[])
    def call(name, args):
        t.calls.append((name, deepcopy(args)))
        t.before(name, args)
        if name == 'ListResidentStates':
            value = {'states': [{'state': deepcopy(t.runtime)}]}
        else:
            value = run(name, args, actor=f['facade'], entry='lineage').raise_for_error()
        t.after(name, args, value)
        return value
    t.call = call
    def ledger():
        return run('GetSharedState', {'lineage_id': body['lineage_id'], 'key': key}, actor=ACTOR).raise_for_error()['value'] or {}
    t.ledger = ledger
    def write(value):
        return run('UpdateSharedState', {'lineage_id': body['lineage_id'], 'key': key, 'value': value}, actor=ACTOR).raise_for_error()
    t.write = write
    def completed(number, *, state='completed'):
        mid = 'msg_' + f'{number:032x}'
        member = f['members'][0]
        msg = resident_input_queue_domain.build_message('user', 'Business task', ACTOR, message_id=mid)
        repo.append_message(member, msg)
        repo.set_input_state(member, mid, state, updated_at=f'2026-11-01T00:00:{number:02d}Z')
        return {'type': 'resident.work_finished', 'subject_resident_id': member, 'payload': {'message_id': mid}}
    t.completed = completed
    def check(event=None):
        current = graph(body['lineage_id'])
        parent = next(b for b in current['function_blocks'] if b['id'] == block['id'])
        elements = {e.get('key'): e['id'] for e in family_definition.family_elements(current, parent)}
        effect_id = elements.get('review_activity' if event else 'notify_periodic_review_task')
        if not effect_id:
            return {'status': 'disabled'}
        component = next(c for c in current['program']['components'] if c['id'] == effect_id)
        wire = next(w for w in current['program']['wires'] if w.get('target') == effect_id and w['kind']=='route')
        if event and not any(w.get('kind') == 'watch' and w.get('source') == wire['source']
                             and w.get('target') == event.get('subject_resident_id') for w in current['program']['wires']):
            return {'status': 'skipped'}
        arguments = {k: v['value'] for k,v in wire['config']['invoke_profiles']['effect']['arguments'].items()}
        event = {**(event or {'type': 'time.reached'}), 'id': 'event_' + uuid.uuid4().hex[:16]}
        def execute(request):
            return CallResult(True, t.call(request.instruction, request.arguments))
        result = Interpreter(parse(component['config']['script']), {'arguments': arguments, 'event': event}, execute).run()
        if result.status != 'succeeded':
            raise RuntimeError(str(result.error))
        return result.outputs
    t.check = check
    def target(rid):
        current = graph(body['lineage_id'])
        parent = next(b for b in current['function_blocks'] if b['id'] == block['id'])
        elements = {e.get('key'): e['id'] for e in family_definition.family_elements(current, parent)}
        wire = next(w for w in current['program']['wires'] if w.get('target') == elements['notify_periodic_review_task'] and w['kind']=='route')
        config = deepcopy(wire['config'])
        config['invoke_profiles']['effect']['arguments']['steward']['value'] = rid
        run('ApplyLineageChanges', {'lineage_id': body['lineage_id'], 'operations': [
            {'op':'update','kind':'wire','id':wire['id'],'changes':{'config':config}}]}, actor=ACTOR).raise_for_error()
    t.target = target
    return t
