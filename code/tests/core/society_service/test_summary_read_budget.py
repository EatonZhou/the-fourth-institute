"""Public summary handler budgets on isolated PostgreSQL, with scoped visibility.

:module: platform.core
"""
import json
from time import perf_counter
from types import SimpleNamespace

import pytest

from management_common.postgres.database import PostgresConnection
from management_portal.hatg.contracts import InstructionError
from management_portal.society_service.resident import catalog as resident_catalog, held_infos as resident_held_infos
from management_portal.society_service.isa import residents
from management_portal.society_service.resident_context import work_summary as work
from tests.support.family_test_support import set_role
from tests.support.society_service_test_support import publish_registered_lineage_members
from tests.support.resident_context_test_support import context  # noqa: F401
from tests.support.resident_conversation_boundaries_test_support import repository  # noqa: F401


@pytest.fixture
def world(repository, context, monkeypatch):
    ids = [f'resident_{100+i:012x}' for i in range(32)]
    publish_registered_lineage_members({'lineage_id': 'lineage_111111111111',
                                       'nodes': [{'id': rid} for rid in ids]})
    for i, rid in enumerate(ids):
        set_role(rid, family_id='fbi_123456789abc', role='member')
        gap = f'msg_{1000+i:032x}'
        repository.set_input_state(rid, gap, 'completed', updated_at='2026-11-19T01:00:00Z')
        context.store.missing_work_round(rid, gap)
        record = resident_catalog.get_catalog().get(rid)
        for j in range(2):
            resident_held_infos.hold(record, {
                'message_id': f'msg_{2000+i*2+j:032x}', 'role': 'user', 'author_id': 'alice',
                'created_at': '2026-11-19T02:00:00Z', 'business_ref': 'other/info',
                'content_parts': [{'type': 'text', 'text': 'unrelated held info'}],
            })
    allowed = set(ids)
    auth_calls = []
    def authorize(actor, requested):
        assert actor == 'budget-reader'
        auth_calls.append(list(requested))
        return set(requested) & allowed
    monkeypatch.setattr(context.source, 'authorized_resident_ids', authorize)
    monkeypatch.setattr(work, 'resident_context', lambda: context)
    monkeypatch.setattr(residents, '_discovery', lambda: context)
    def read(selected, maintenance=True):
        args = {'resident_ids': selected, 'include_maintenance': maintenance}
        return residents.get_resident_summaries(SimpleNamespace(
            caller='budget-reader', argument=lambda name, default=None: args.get(name, default)))
    return SimpleNamespace(repo=repository, context=context, ids=ids, allowed=allowed,
                           auth_calls=auth_calls, read=read)


def test_batch_query_budget(world, monkeypatch):
    sql, states, messages = [], [], []
    execute = PostgresConnection.execute
    statuses = world.repo.input_statuses_by_id
    stored = world.repo.messages.stored_messages_many
    def counted_sql(self, statement, parameters=None, **kwargs):
        sql.append(str(statement))
        return execute(self, statement, parameters, **kwargs)
    def counted_states(keys):
        states.append(list(keys))
        return statuses(keys)
    def counted_messages(keys):
        messages.append(list(keys))
        return stored(keys)
    monkeypatch.setattr(PostgresConnection, 'execute', counted_sql)
    monkeypatch.setattr(world.repo, 'input_statuses_by_id', counted_states)
    monkeypatch.setattr(world.repo.messages, 'stored_messages_many', counted_messages)
    samples = []
    from management_common.state.notifications import GenerationCache
    for size in (1, 8, 32):
        # Setup has already read individual traces. Compare cold batch
        # lookups at each size so those single-key hits do not skew the budget.
        monkeypatch.setattr(world.repo.agent_data.chat, "_trace_cache", GenerationCache())
        sql.clear(); states.clear(); messages.clear()
        start = perf_counter()
        result = world.read(world.ids[:size])
        elapsed = perf_counter() - start
        assert len(result['summaries']) == size
        for i, row in enumerate(result['summaries']):
            assert row['reminder']['message_id'] == work.derived_message_identity(
                work.REMINDER_REF, world.ids[i], f'msg_{1000+i:032x}')
        writes = [q for q in sql if q.lstrip().split(None, 1)[0].upper() in
                  {'INSERT', 'UPDATE', 'DELETE', 'ALTER', 'CREATE', 'DROP'}]
        assert not writes, writes
        sample = {'size': size, 'queries': len(sql), 'state_batches': len(states),
                  'message_batches': len(messages), 'seconds': round(elapsed, 6)}
        samples.append(sample)
        print('SUMMARY_BUDGET ' + json.dumps(sample))
    assert max(s['queries'] for s in samples) <= samples[0]['queries'] + 2, samples
    assert all(s['state_batches'] <= 2 and s['message_batches'] <= 2 for s in samples), samples


def test_batch_visibility_and_accepted_protection_refresh_each_request(world):
    first, second, third = world.ids[:3]
    initial = world.read([first, second, third])['summaries']
    accepted = {**initial[0]['reminder'], 'role': 'user', 'author_id': 'alice',
                'business_ref': work.REMINDER_REF, 'created_at': '2026-11-19T03:00:00Z'}
    world.repo.accept_user_message(first, accepted)
    world.repo.commit_user_message(first, accepted)
    before = world.repo.stored_message(first, accepted['message_id'])
    record = resident_catalog.get_catalog().get(second)
    resident_held_infos.hold(record, {**accepted, 'message_id': 'msg_' + 'f'*32})
    world.allowed.remove(third)
    result = world.read([first, second, third, first])
    assert result['unavailable_resident_ids'] == [third]
    assert [r['resident_id'] for r in result['summaries']] == [first, second]
    assert all('reminder' not in row for row in result['summaries'])
    assert world.repo.stored_message(first, accepted['message_id']) == before
    world.allowed.clear()
    assert world.read([first]) == {'summaries': [], 'unavailable_resident_ids': [first]}
    assert world.auth_calls


@pytest.mark.parametrize('conflict', ['unrelated', 'receipt_only'])
def test_batch_does_not_treat_conflicting_acceptance_as_absence(world, conflict):
    rid = world.ids[0]
    reminder = world.read([rid])['summaries'][0]['reminder']
    if conflict == 'unrelated':
        world.repo.accept_user_message(rid, {**reminder, 'role': 'user', 'author_id': 'alice',
            'business_ref': 'wrong/business', 'created_at': '2026-11-19T03:00:00Z'})
    else:
        world.repo.set_input_state(rid, reminder['message_id'], 'completed')
    with pytest.raises(InstructionError):
        world.read([rid])


def test_summary_payload_and_gap_volume_does_not_add_round_trips(world, monkeypatch):
    for i, rid in enumerate(world.ids):
        world.context.store.write_work_summary(rid, rid, {'current_focus': 'work ' * 200}, [], {}, temporal=True)
        for j in range(10):
            mid = f'msg_{10000+i*10+j:032x}'
            world.repo.set_input_state(rid, mid, 'completed', updated_at='2026-11-20T00:00:00Z')
            world.context.store.missing_work_round(rid, mid)
    sql = []
    execute = PostgresConnection.execute
    def counted(self, statement, parameters=None, **kwargs):
        sql.append(str(statement))
        return execute(self, statement, parameters, **kwargs)
    monkeypatch.setattr(PostgresConnection, 'execute', counted)
    start = perf_counter()
    result = world.read(world.ids)
    elapsed = perf_counter() - start
    assert len(result['summaries']) == 32
    for i, row in enumerate(result['summaries']):
        assert row['summary']['current_focus'] == 'work ' * 200
        assert len(row['missing_message_ids']) == 11
        assert row['reminder']['message_id'] == work.derived_message_identity(
            work.REMINDER_REF, world.ids[i], f'msg_{1000+i:032x}')
    print('SUMMARY_VOLUME ' + json.dumps({'size': 32, 'missing_inputs': 352,
        'summary_characters': 32000, 'held_infos': 64, 'queries': len(sql), 'seconds': round(elapsed, 6)}))
    assert len(sql) <= 20
    assert all(q.lstrip().split(None, 1)[0].upper() not in
               {'INSERT', 'UPDATE', 'DELETE', 'ALTER', 'CREATE', 'DROP'} for q in sql)
