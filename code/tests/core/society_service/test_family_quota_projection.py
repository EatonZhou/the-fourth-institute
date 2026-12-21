"""Facade quota controls identify exact live owners without executing work.

:module: resident.conversation
:design: decision_44cf587c1721, decision_ccbb1cac24aa
"""
from types import SimpleNamespace
import pytest

from management_common.state.notifications import GenerationCache
from management_portal.society_service import facade_members
from management_portal.society_service.family import roster as family_roster
from management_portal.society_service.family import quota_projection as projection
from management_portal.society_service.resident import protocol as resident_protocol
from tests.support.resident_execution_test_support import resident_record, input_delivery  # noqa: F401


@pytest.fixture
def view(monkeypatch):
    records = {name: {'resident_id': name, 'lineage_id': 'lineage', 'title': name + ' name',
                     'family': {'role': 'facade' if name in {'facade', 'inner'} else name if name in {'router', 'steward'} else 'member'}}
               for name in ('facade', 'inner', 'worker', 'other', 'router', 'steward')}
    states, links, tasks, reviews, gates = {}, {}, [], {}, {}
    hidden, denied, queried = set(), set(), []
    repository = SimpleNamespace(
        input_states=lambda rid, states: [dict(value, message_id=mid) for (target, mid), value in entries.items()
                                         if target == rid and value.get('state') in states],
        input_states_by_id=lambda pairs: {key: states[key] for key in pairs if key in states},
    )
    entries = states
    repository.input_statuses = repository.input_states
    repository.input_statuses_by_id = repository.input_states_by_id
    monkeypatch.setattr(projection.resident_conversation_stream, 'get_repository', lambda: repository)
    monkeypatch.setattr(projection.resident_record_domain, 'resident_intake_state', lambda record: 'open')
    from management_portal.society_service.state_store import get_lineage_data_store
    store = get_lineage_data_store()
    read_admissions = store.residents.admission_records
    batches = []
    def admissions(ids):
        batches.append(set(ids))
        return [records[rid] for rid in ids if rid in records]
    monkeypatch.setattr(store.residents, 'admission_records', admissions)
    relays = store.family_relays
    def unfinished(fid):
        return {mid: link for mid, link in links.get(fid, {}).items()
                if link['resident_id'] == 'inner' or projection._unfinished(states.get(
                    (link['resident_id'], link['message_id']), {}))}
    def selected(requests):
        return {fid: {mid: links[fid][mid] for mid in mids if mid in links.get(fid, {})}
                for fid, mids in requests.items()}
    monkeypatch.setattr(relays, 'unfinished_links', unfinished)
    monkeypatch.setattr(relays, 'links_for', selected)
    # Fixture IDs repeat across cases and the mocked roster emits no invalidations.
    monkeypatch.setattr(family_roster, '_display_rosters', GenerationCache())
    membership_batches = []
    def roster(rid):
        return ['worker'] if rid in {'facade', 'inner'} else []
    def rosters(connection, ids):
        membership_batches.append(set(ids))
        return {rid: ("family_" + rid, roster(rid)) for rid in ids if roster(rid)}
    monkeypatch.setattr(facade_members, 'read_rosters', rosters)
    monkeypatch.setattr(facade_members, 'read', lambda connection, rid: roster(rid))
    monkeypatch.setattr(projection.family_task_receipts, 'task_targets', lambda lineage, fid, mids: [task for task in tasks
                        if task['facade'] == fid and task['facts']['message_id'] in mids])
    monkeypatch.setattr(projection.resident_access, 'actor_can_manage_residents', lambda actor: actor == 'actor')
    monkeypatch.setattr(projection.resident_access, 'personal_access_reaches',
                        lambda record, actor, operation: record['resident_id'] not in hidden)
    def restart_permission(record, actor, *, actions):
        assert actions == ('RestartSession',)
        return {'RestartSession': record['resident_id'] not in denied}
    monkeypatch.setattr(projection.resident_access, 'resident_allows', restart_permission)
    monkeypatch.setattr(projection.role_intake, 'auto_migration_enabled', lambda record: False)
    def project(snapshots, *, resident_records):
        queried.append(set(snapshots))
        return {rid: {'state': {'execution_gate': gates.get(rid, {'state': 'closed', 'reason': 'quota_threshold'})}}
                for rid in snapshots}
    monkeypatch.setattr(projection.resident_execution_gate, 'project_states', project)
    def link(source, mid, target, dest, state='queued'):
        links.setdefault(source, {})[mid] = {'resident_id': target, 'message_id': dest}
        states[(source, mid)] = {'state': 'completed'}
        states[(target, dest)] = {'state': state}
    def task(target, message, original, state='queued'):
        states[('facade', original)] = {'state': 'queued'}
        states[(target, message)] = {'state': state}
        tasks.append({'facade': 'facade', 'target': target, 'message_id': message, 'facts': {'message_id': original}})
    return SimpleNamespace(**locals(), read=lambda: projection.quota_switch(records['facade'], 'actor')['targets'])


def test_exact_linked_owners_multiple_requests_and_permissions(view):
    view.link('facade', 'a', 'worker', 'm1')
    view.link('facade', 'b', 'worker', 'm2')
    view.link('facade', 'c', 'other', 'm3')
    view.denied.add('other')
    result = {row['target_resident_id']: row for row in view.read()}
    assert set(result) == {'worker', 'other'}
    assert result['worker']['request_message_ids'] == ['a', 'b']
    assert result['worker']['target_title'] == 'worker name'
    assert result['worker']['target_role_label'] == '成员'
    assert result['worker']['can_manage'] is True
    assert result['other']['can_manage'] is False
    assert view.batches == [{'worker', 'other'}]
    assert result['worker']['reason'] == 'auto_switch_disabled'
    assert view.queried == [{'worker', 'other'}]


@pytest.mark.parametrize('terminal', ['completed', 'cancelled'])
def test_finished_worker_is_not_a_blocker(view, terminal):
    view.link('facade', 'a', 'worker', 'm', terminal)
    assert view.read() == []


def test_disabled_account_routes_recovery_to_the_linked_worker(view):
    view.link('facade', 'ssd', 'worker', 'm1')
    view.link('facade', 'kimi', 'worker', 'm2')
    view.gates['worker'] = {'state': 'open', 'reason': '', 'account_id': 'claude_two',
                            'account_blockers': ['account_disabled', 'login_expired']}
    result, = view.read()
    assert result['state'] == 'account_blocked'
    assert result['request_message_ids'] == ['kimi', 'ssd']
    assert result['target_resident_id'] == 'worker'
    assert result['can_manage']
    assert '已停用' in result['message'] and '登录已失效' in result['message']


def test_session_restart_receipt_survives_batched_target_read(view, monkeypatch):
    from tests.support.lineage_catalog_test_support import LINEAGE_ID, _lineage_definition, _record
    from management_portal.society_service.resident import workspace_storage

    worker = 'resident_111111111111'
    view.store.put_lineage_definition(LINEAGE_ID, _lineage_definition(), {})
    view.store.put_resident_record(worker, dict(_record(worker), session_restart={'status': 'accepted'}))
    monkeypatch.setattr(view.store.residents, 'admission_records', view.read_admissions)
    monkeypatch.setattr(workspace_storage, 'bindings_for_residents',
                        lambda *_: pytest.fail("quota projection loaded Workspace bindings"))
    view.link('facade', 'a', worker, 'm')
    view.gates[worker] = {'state': 'open', 'account_blockers': ['account_disabled']}
    target, = view.read()
    assert (target['state'], target['reason']) == ('switching', 'account_switch_in_progress')


def test_finished_history_does_not_load_group_or_reply_details(view, monkeypatch):
    for i in range(500):
        view.link('facade', f'old-{i}', 'worker', f'finished-{i}', 'completed')
    view.link('facade', 'current', 'worker', 'unfinished')
    probes = []
    read = view.repository.input_statuses_by_id

    def observe(keys):
        probes.extend(keys)
        return read(keys)

    monkeypatch.setattr(view.repository, 'input_statuses_by_id', observe)
    from management_portal.society_service.resident import mailbox
    monkeypatch.setattr(mailbox, 'InputProjection', lambda *_: pytest.fail("quota read expanded group history"))
    result = view.read()
    assert result[0]['request_message_ids'] == ['current']
    assert probes == [('worker', 'unfinished')]
    assert view.membership_batches == [{'worker'}]


def test_finished_targets_use_batch_identity_without_workspace_hydration(view, monkeypatch):
    for i in range(100):
        rid = f'old-worker-{i}'
        view.records[rid] = {'resident_id': rid, 'lineage_id': 'lineage', 'family': {'role': 'member'}}
        view.link('facade', f'old-{i}', rid, f'finished-{i}', 'completed')
    view.link('facade', 'current', 'worker', 'unfinished')
    def full(rid):
        pytest.fail(f"quota controls loaded the full record for {rid}")
    monkeypatch.setattr(projection.resident_record_domain, 'find_resident', full)
    assert view.read()[0]['request_message_ids'] == ['current']
    assert view.batches == [{'worker'}]


def test_status_reads_do_not_hydrate_replies_or_work(input_delivery, monkeypatch):
    repository = projection.resident_conversation_stream.get_repository()
    rid = input_delivery['resident_id']
    repository.set_input_state(rid, 'status-read', 'completed')
    def forbidden(*args):
        raise AssertionError('status-only reads must not hydrate replies/work')
    monkeypatch.setattr(repository.inputs, '_fill_replies_many', forbidden)
    monkeypatch.setattr(repository.inputs, '_fill_work_many', forbidden)
    assert repository.input_statuses_by_id([(rid, 'status-read')])[(rid, 'status-read')]['state'] == 'completed'
    assert any(row['message_id'] == 'status-read' for row in repository.input_statuses(rid, states=('completed',)))


def test_cancelled_source_hidden_member_and_nonquota_do_not_offer_switch(view):
    view.link('facade', 'a', 'worker', 'm')
    view.states[('facade', 'a')] = {'state': 'cancelled'}
    view.link('facade', 'b', 'other', 'o')
    view.hidden.add('other')
    assert view.read() == []
    view.hidden.clear()
    for gate in ({'state': 'unknown', 'reason': 'quota_unknown'}, {'state': 'closed', 'reason': 'manual'}, {'state': 'open'}):
        view.gates['other'] = gate
        assert view.read() == []


def test_role_tasks_need_matching_original_and_accepted_unfinished_input(view):
    view.task('router', 'r1', 'a')
    view.task('steward', 's1', 'b')
    view.task('other', 'not-accepted', 'c')
    del view.states[('other', 'not-accepted')]
    view.task('worker', 'done', 'd', 'completed')
    result = {row['target_resident_id']: row for row in view.read()}
    assert set(result) == {'router', 'steward'}
    assert result['router']['target_role'] == 'router'
    assert result['router']['request_message_ids'] == ['a']
    view.states[('facade', 'a')] = {'state': 'cancelled'}
    assert [row['target_resident_id'] for row in view.read()] == ['steward']


def test_nested_facade_uses_real_worker_and_preserves_outer_request(view):
    view.link('facade', 'a', 'inner', 'inner-message', 'completed')
    view.link('inner', 'inner-message', 'worker', 'work')
    assert view.read()[0]['target_resident_id'] == 'worker'
    assert view.read()[0]['request_message_ids'] == ['a']
    assert all('inner' not in batch and 'facade' not in batch for batch in view.queried)
    view.links['inner']['inner-message'] = {'resident_id': 'facade', 'message_id': 'a'}
    assert view.read() == []  # malformed cycle cannot invent a target


def test_admission_review_only_current_selection_and_no_random_role(view):
    view.states[('facade', 'a')] = {'state': 'queued'}
    assert view.read() == []
    assert view.queried[-1] == set()
    view.states[('facade', 'a')] = {'state': 'cancelled'}
    assert view.read() == []


def test_protocol_exposes_facade_targets_and_suppresses_closed_or_forbidden(view, monkeypatch):
    view.link('facade', 'a', 'worker', 'm')
    monkeypatch.setattr(resident_protocol, '_send_problem', lambda record, actor, allowed: (allowed, ''))
    monkeypatch.setattr(resident_protocol.resident_execution_provider, 'provider_for', lambda record: SimpleNamespace(
        capabilities=SimpleNamespace(supports_active_turn_input=True, supports_media=True, local_tools=True)))
    target = SimpleNamespace(record=view.records['facade'])
    read = lambda state, allowed: resident_protocol._conversation_controls(target, 'actor', state, allowed=allowed)['quota_switch']
    assert read({}, True)['targets'][0]['target_resident_id'] == 'worker'
    assert read({'intake_state': 'closed'}, True) == {'targets': []}
    assert read({}, False) == {'targets': []}
