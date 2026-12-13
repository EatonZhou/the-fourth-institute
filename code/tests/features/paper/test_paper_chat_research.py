':feature: workbench\n\n:module: resource.index-search'

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from management_portal.features.paper import chat_research as research, reader_service as paper_reader_service


def test_slots_atomic_selection_account_scope_and_no_creation(monkeypatch):
    monkeypatch.setattr(research.isa_client, 'call', lambda *a, **k: pytest.fail('must not create/read unbound Resident'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda _: research.reserve_slot(actor='alice', operation_id='one', title='Research'), range(4)))
    assert all(v == values[0] for v in values)
    key = values[0]['slot_id']
    assert research.catalog({}, actor='alice')['selected'] is None
    research.select_slot(actor='alice', slot_id=key)
    assert research.catalog({}, actor='alice')['selected']['slot_id'] == key
    with pytest.raises(KeyError):
        research.select_slot(actor='bob', slot_id=key)
    with pytest.raises(ValueError, match='operation_conflict'):
        research.reserve_slot(actor='alice', operation_id='one', title='Changed')
    other = research.reserve_slot(actor='alice', operation_id='two', title='Independent')
    assert other['slot_id'] != key


def test_index_rechecks_old_acl_versions_without_changing_selected_slot(monkeypatch):
    calls = []
    revoked = set()
    def read(actor, document):
        calls.append((actor, dict(document)))
        if document['paper_id'] in revoked:
            raise PermissionError('revoked')
    monkeypatch.setattr(paper_reader_service, 'production_service', lambda: SimpleNamespace(read=read))
    key = research.reserve_slot(actor='alice', operation_id='material', title='Research')['slot_id']
    research.select_slot(actor='alice', slot_id=key)
    one = {'paper_id': 'paper_000000000001', 'attachment_id': 'attachment-a', 'attachment_version': '1'}
    two = {**one, 'paper_id': 'paper_000000000002'}
    for doc in [one, two, {**one, 'attachment_version': '2'}]:
        research.index_document(actor='alice', slot_id=key, document=doc)
    assert research.catalog({}, actor='alice')['selected']['slot_id'] == key
    assert [d['attachment_version'] for d in research.material_index(actor='alice', slot_id=key)['documents']] == ['2', '1']
    revoked.add(one['paper_id'])
    value = research.material_index(actor='alice', slot_id=key)
    assert value['documents'] == [two] and len(value['warnings']) == 1
    with pytest.raises(KeyError):
        research.index_document(actor='bob', slot_id=key, document=one)
    assert all(actor == 'alice' for actor, _ in calls)


def test_provision_rejects_shared_lineage_without_creating_or_changing_slot(monkeypatch):
    key = research.reserve_slot(actor='alice', operation_id='private', title='Private')['slot_id']
    fake_store = SimpleNamespace(get=lambda *a: {'value': {'lineage_id': 'lineage_shared', 'resident_id': 'resident_leader'}})
    monkeypatch.setattr(research.presentation_store, 'get_portal_ui_state_store', lambda: fake_store)
    def call(actor, instruction, args, **kw):
        assert instruction == 'GetLineage'
        return {'lineage': {'lineage_membership': 'formal', 'created_by': 'alice'}}
    monkeypatch.setattr(research.isa_client, 'call', call)
    with pytest.raises(PermissionError, match='personal Lineage'):
        research.provision_slot(actor='alice', slot_id=key)
    assert research.get_slot(actor='alice', slot_id=key)['state'] == 'unbound'


def test_adapter_research_identity_stable_across_documents_and_no_code_root(monkeypatch):
    from management_portal.web.views import resident_workspace_adapter as adapter
    slot = research.reserve_slot(actor='alice', operation_id='identity', title='Research')
    slot.update(state='bound', resident_id='resident_own', lineage_id='lineage_private')
    with research.presentation_store.database().transaction() as connection:
        research._put(connection, 'alice', research.SLOTS, slot['slot_id'], slot)

    def get_resident(actor, operation, arguments):
        assert (actor, operation, arguments) == ('alice', 'GetResident', {'resident_id': 'resident_own'})
        return {'resident': {'lineage_id': 'lineage_private'}}

    papers = ['paper_000000000001', 'paper_000000000002']
    def read(actor, document):
        assert actor == 'alice' and document['paper_id'] in papers

    monkeypatch.setattr(research.isa_client, 'call', get_resident)
    monkeypatch.setattr(paper_reader_service, 'production_service', lambda: SimpleNamespace(read=read))
    for paper in papers:
        context = {'expected_principal': 'alice', 'document': {'paper_id': paper,
            'attachment_id': 'attachment', 'attachment_version': 'v1'}}
        shown = adapter._context_for('paper', 'research:' + slot['slot_id'], '', context,
                                    actor='alice', include_prompt_context=True)
        identity = adapter._ensure('alice', 'paper', 'research:' + slot['slot_id'], shown, create=True)
        assert identity == {'resident_id': 'resident_own', 'lineage_id': 'lineage_private'}
        assert 'working_directory' not in shown
        value = adapter.prepare_workspace('alice', {'surface': 'paper', 'workspace_key': 'research:' + slot['slot_id'],
                                                     'context': context, 'message': 'Discuss this paper'})
        reference = value['initial_context']['structured_reference']
        admitted = research.resolve_reference(actor='alice', target_resident_id='resident_own', reference=reference)
        assert admitted['current_document'] == context['document']
        assert [item['paper_id'] for item in admitted['documents']] == [paper, *papers[:papers.index(paper)]]
        with pytest.raises(ValueError, match='current Paper must match'):
            research.resolve_reference(actor='alice', target_resident_id='resident_own', reference={
                **reference, 'current_document': {**context['document'], 'attachment_version': 'unadmitted'},
            })
    indexed = research.material_index(actor='alice', slot_id=slot['slot_id'])
    assert [doc['paper_id'] for doc in indexed['documents']] == papers
    with pytest.raises(PermissionError):
        research.workspace_context(actor='bob', slot_id=slot['slot_id'],
            context={'expected_principal': 'alice'}, include_materials=True)


def test_final_resolver_all_materials_or_nothing_and_target_actor(monkeypatch):
    key = research.reserve_slot(actor='alice', operation_id='final', title='Research')['slot_id']
    with research.presentation_store.database().transaction() as db:
        research._put(db, 'alice', research.SLOTS, key, {'state': 'bound', 'resident_id': 'resident_one', 'materials_workspace_id': 'workspace_private'})
    doc = {'paper_id': 'paper_000000000001', 'attachment_id': 'a', 'attachment_version': 'v1'}
    ref = {'type': 'paper.research', 'version': 33, 'slot_id': key, 'expected_principal': 'alice', 'documents': [doc]}
    calls = []
    monkeypatch.setattr(research, '_document', lambda actor, document: calls.append((actor, document)) or document)
    snapshot = research.resolve_reference(actor='alice', target_resident_id='resident_one', reference=ref)
    assert snapshot['documents'] == [doc]
    assert snapshot['workspace_index']['directory'] == 'workspace_private/file/paper-research-materials/indexes/' + key
    assert 'grant no later access' in snapshot['workspace_index']['read_policy']
    for actor, target, changed in [('bob', 'resident_one', {**ref, 'expected_principal': 'bob'}),
                                   ('alice', 'resident_two', ref)]:
        with pytest.raises((KeyError, PermissionError)):
            research.resolve_reference(actor=actor, target_resident_id=target, reference=changed)
    monkeypatch.setattr(research, '_document', lambda *a: (_ for _ in ()).throw(PermissionError('revoked')))
    with pytest.raises(PermissionError):
        research.resolve_reference(actor='alice', target_resident_id='resident_one', reference=ref)
    with pytest.raises(ValueError):
        research.resolve_reference(actor='alice', target_resident_id='resident_one', reference={**ref, 'path': '/private'})


def test_api_does_not_accept_actor_resident_or_stale_principal(monkeypatch):
    monkeypatch.setattr(research, 'provision_slot', lambda **kw: pytest.fail('no provisioning'))
    for payload in [dict(expected_principal='bob', operation_id='a', title='a'),
                    dict(expected_principal='alice', operation_id='a', title='a', actor='bob'),
                    dict(expected_principal='alice', operation_id='a', title='a', resident_id='resident_other')]:
        with pytest.raises((ValueError, PermissionError)):
            research.create_chat(payload, 'alice')


def test_mismatched_ama_leader_has_no_creation_side_effect(monkeypatch):
    from management_portal.society_service.resident import handoff as resident_handoff
    key = research.reserve_slot(actor='alice', operation_id='mismatch', title='Research')['slot_id']
    monkeypatch.setattr(research.presentation_store, 'get_portal_ui_state_store', lambda: SimpleNamespace(get=lambda *a:
        {'value': {'lineage_id': 'lineage_personal', 'resident_id': 'resident_leader'}}))
    calls = []
    def call(actor, instruction, args, **kw):
        calls.append(instruction)
        if instruction == 'GetLineage':
            return {'lineage': {'lineage_membership': 'personal', 'created_by': 'alice'}}
        if instruction == 'GetResident':
            return {'resident': {'resident_id': 'resident_leader', 'lineage_id': 'lineage_other'}}
        pytest.fail('no creation permitted')
    monkeypatch.setattr(research.isa_client, 'call', call)
    monkeypatch.setattr(resident_handoff, 'ensure_invocation_resident', lambda **kw: pytest.fail('no Resident creation'))
    with pytest.raises(PermissionError, match='leader reference'):
        research.provision_slot(actor='alice', slot_id=key)
    assert calls == ['GetLineage', 'GetResident']


def test_legacy_catalog_reads_visible_references_without_creating_or_migrating(monkeypatch):
    from management_portal.workbench import service
    monkeypatch.setattr(research,'list_slots',lambda **k:[])
    from management_portal.features.paper import conversations
    for actor, key, rid in [('alice','paper:paper_000000000001','resident_visible'),
                            ('alice','collection:old','resident_denied'),
                            ('bob','paper:paper_000000000002','resident_bob')]:
        conversations.get_portal_ui_state_store().put(actor, conversations.NAMESPACE,
            'surface-chat:' + actor + ':paper:' + key, {'resident_id':rid})
    calls=[]
    monkeypatch.setattr('management_portal.permission_system.readable_ids',
                        lambda *args, **kwargs: {'resident_visible'})
    def call(actor,name,args,**kwargs):
        calls.append((actor,name,args))
        assert actor=='alice'
        if name == 'SearchResidents':
            assert args['resident_ids'] == ['resident_visible']
            return {'residents': [{'resident_id': 'resident_visible', 'title': 'Existing history',
                                   'lineage_id': 'lineage_111111111111'}]}
        assert name=='GetResident'
        if args['resident_id']=='resident_denied':raise research.isa_client.InstructionError('instruction.forbidden', 'revoked')
        assert args['resident_id']=='resident_visible'
        return {'resident':{'title':'Existing history','lineage_id':'lineage_111111111111'}}
    monkeypatch.setattr(research.isa_client,'call',call)
    value=research.catalog({},actor='alice')
    assert value['selected'] is None
    assert value['slots']==[{'state':'bound','workspace_key':'paper:paper_000000000001','title':'Existing history','resident_id':'resident_visible'}]
    assert len(calls)==2
    assert value.get('deleted', []) == []  # Revocation is not deletion.
    def unavailable(*args, **kwargs):
        raise research.isa_client.InstructionError('instruction.owner_unavailable', 'offline')
    monkeypatch.setattr(research.isa_client, 'call', unavailable)
    with pytest.raises(research.isa_client.InstructionError, match='offline'):
        research.catalog({}, actor='alice')


def test_research_list_batches_titles_and_preserves_binding(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    ids = [f'resident_{i:012x}' for i in range(101)]
    rows = [(str(i), {'slot_id': str(i), 'resident_id': rid, 'lineage_id': 'home'})
            for i, rid in enumerate(ids + [ids[0]])]
    monkeypatch.setattr(research.presentation_store, 'database', lambda: SimpleNamespace(read=nullcontext))
    monkeypatch.setattr(research.presentation_store, 'association_items', lambda *args: rows)
    monkeypatch.setattr('management_portal.permission_system.readable_ids',
                        lambda action, key, values, actor: set(values))
    sizes = []
    def search(actor, name, args):
        assert name == 'SearchResidents' and actor == 'alice'
        sizes.append(len(args['resident_ids']))
        return {'residents': [{'resident_id': rid, 'lineage_id': 'home', 'title': rid}
                              for rid in reversed(args['resident_ids'])]}
    monkeypatch.setattr(research.isa_client, 'call', search)
    assert [row['title'] for row in research.list_slots(actor='alice')] == ids + [ids[0]]
    assert sizes == [50, 50, 1]
    rows[0][1]['lineage_id'] = 'elsewhere'
    with pytest.raises(PermissionError, match='moved'):
        research.list_slots(actor='alice')
