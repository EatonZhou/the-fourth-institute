"""Deleted reference recovery with disposable real owners; no production deletion.

:module: resource.index-search

:feature: workbench
"""
from tests.support.paper_research_deleted_test_support import prepare
import pytest
from tests.support.cross_owner_storage_test_support import owners, ACTOR
from management_portal.features.paper import chat_research as research
from management_portal.hatg.contracts import InstructionError




@pytest.mark.parametrize('kind',['current-slot','other-slot','legacy'])
def test_deleted_reference_does_not_break_catalog(owners,monkeypatch,kind):
    native,create=prepare(owners,monkeypatch)
    live=create('Surviving research');dead=create('Deleted research')
    research.select_slot(actor=ACTOR,slot_id=(dead if kind=='current-slot' else live)['slot_id'])
    if kind=='legacy':
        from management_portal.web.views import resident_workspace_adapter as adapter
        identity=adapter._workspace_identity(ACTOR,'paper','paper:paper_0123456789ab')
        # Frozen legacy reference to an already existing private Resident.
        # New public personal roles are no longer a supported creation API.
        from management_portal.workbench.service import get_service
        store = get_service().store
        app = store.get('workbench_030303030177', ACTOR)
        app['bindings']['personal-history'] = {'lineage_id': dead['lineage_id'],
            'residents': {identity['resident_scope']: dead['resident_id']}}
        saved = store.update(app['workbench_id'], {'bindings': app['bindings']}, ACTOR, app['revision'])
        store.publish(app['workbench_id'], ACTOR, saved['revision'])
        target=dead
        research.select_chat({'workspace_key':'paper:paper_0123456789ab','expected_principal':ACTOR},ACTOR)
    else:target=dead
    # The isolated fixture explicitly authorizes deletion of this one disposable
    # identity; keep the real PAR check rather than bypassing the ISA guard.
    from management_portal.permission_system.facts import collect_portal_facts
    owners.permissions.instance.sync(collect_portal_facts(owners.resource))
    owners.permissions.grant(ACTOR, target['resident_id'], '@admin')
    assert owners.permissions.holds(ACTOR, '@admin', target['resident_id'])
    # Exercise the same-second deletion boundary deterministically: its
    # Workspace relationships change, while the accepted live source remains
    # authoritative. The trusted domain identity must survive the fixture seam.
    from management_portal.society_service.resident import domain_common as resident_domain_common
    live_time = owners.descriptors.get(target['resident_id'])['updated_at']
    with monkeypatch.context() as clock:
        clock.setattr(resident_domain_common, 'now_iso', lambda: live_time)
        research.isa_client.call(ACTOR, 'ApplyLineageChanges', {
            'lineage_id': target['lineage_id'],
            'operations': [{'op': 'delete', 'kind': 'resident', 'id': target['resident_id']}],
        }, key='delete-fixture-'+kind)
    with pytest.raises(InstructionError) as error:
        research.isa_client.call(ACTOR,'GetResident',{'resident_id':target['resident_id']})
    assert error.value.code=='instruction.not_found'
    for _ in range(2):
        catalog=research.catalog({},actor=ACTOR)
        assert any(item['slot_id']==live['slot_id'] and item['state']=='bound' for item in catalog['slots'])
        assert not any(item['resident_id']==target['resident_id'] for item in catalog['legacy'])
        if kind in ('current-slot','legacy'):
            assert catalog['selected'] is None and catalog['selected_legacy'] is None
        else:assert catalog['selected']['slot_id']==live['slot_id']
    with research.presentation_store.database().read() as connection:
        # Stale references/history aren't deleted, and no repair creates a replacement.
        assert research._get(connection,ACTOR,research.SLOTS,dead['slot_id'])['resident_id']==dead['resident_id']
    assert research.get_slot(actor=ACTOR,slot_id=live['slot_id'])['resident_id']==live['resident_id']


@pytest.mark.parametrize('code',['instruction.forbidden','instruction.owner_unavailable','instruction.failed'])
def test_catalog_never_mistakes_owner_or_permission_failure_for_deletion(owners,monkeypatch,code):
    _,create=prepare(owners,monkeypatch)
    slot=create('Permission intact');research.select_slot(actor=ACTOR,slot_id=slot['slot_id'])
    call=research.isa_client.call
    def fail(actor,instruction,arguments,**kwargs):
        if instruction=='GetResident' and arguments.get('resident_id')==slot['resident_id']:
            raise InstructionError(code,'synthetic owner failure')
        return call(actor,instruction,arguments,**kwargs)
    monkeypatch.setattr(research.isa_client,'call',fail)
    with pytest.raises(InstructionError) as error:research.catalog({},actor=ACTOR)
    assert error.value.code==code
    with research.presentation_store.database().read() as connection:
        assert research._get(connection,ACTOR,research.SELECTION,'active')['slot_id']==slot['slot_id']


def test_missing_without_deletion_preserves_selection(owners, monkeypatch):
    _, create = prepare(owners, monkeypatch)
    slot = create('Temporarily unavailable')
    research.select_slot(actor=ACTOR, slot_id=slot['slot_id'])
    call = research.isa_client.call

    def missing(actor, instruction, arguments, **kwargs):
        if instruction == 'GetResident' and arguments.get('resident_id') == slot['resident_id']:
            raise InstructionError('instruction.not_found', 'missing')
        return call(actor, instruction, arguments, **kwargs)

    monkeypatch.setattr(research.isa_client, 'call', missing)
    result = research.catalog({}, actor=ACTOR)
    assert result['deleted'] == []
    assert result['selected'] == {'slot_id': slot['slot_id'], 'state': 'unavailable'}
