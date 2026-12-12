"""A facade represents all Family work without reopening finished requests.

:module: lineage.hatg
:importance: P1
:aspects: functional, behavior
:design: decision_44cf587c1721
"""
import copy
from pathlib import Path

import pytest

from management_portal.society_service import facade_members
from management_portal.society_service.family import activity as family_activity, facade as family_facade; from management_portal.society_service.resident import protocol as resident_protocol
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident import conversation_records as resident_conversation_records
from tests.support.directory_fixture_support import install_directory_owners
from tests.support.family_test_support import mock_family_rosters
from tests.support.family_facade_test_support import facade, input_delivery, resident_record  # noqa: F401

ROUTER = 'resident_111111111111'
STEWARD = 'resident_222222222222'
MEMBER = 'resident_333333333333'
DELETED = 'resident_444444444444'
INNER = 'resident_555555555555'


@pytest.fixture
def family(facade, monkeypatch):
    repo = resident_conversation_stream.get_repository()
    store = repo.state_store
    install_directory_owners()
    source_states = {}
    repo._fixture_activity_states = source_states
    # Both member state and the facade snapshot read the same live facts.
    live_states = repo.projection._states

    def fixture_states(ids, *, include_snapshot):
        result = live_states(ids, include_snapshot=include_snapshot)
        for rid in result.keys() & source_states.keys():
            if include_snapshot:
                result[rid]["state"] = copy.deepcopy(source_states[rid])
            else:
                result[rid] = copy.deepcopy(source_states[rid])
        return result

    monkeypatch.setattr(repo.projection, "_states", fixture_states)
    for rid in (ROUTER, STEWARD, MEMBER, DELETED, INNER):
        record = copy.deepcopy(facade)
        record.update(resident_id=rid, family={})
        owned = record['owned_workspace']
        owned['path'] = str(Path(record['workspace_path']) / 'residents' / rid / 'workspace')
        Path(owned['path']).mkdir(parents=True)
        from management_portal.society_service.resource_client import workspace_id_for_path
        owned['workspace_id'] = workspace_id_for_path(owned['path'])
        record['owned_workspace_id'] = owned['workspace_id']
        store.put_resident_record(rid, record)
    # Retain a busy historical projection to prove it cannot count as live work.
    put_state(repo, DELETED, 'running', queued=9)
    store.remove_residents([{'resident_id': DELETED, 'deleted_at': '2026-10-08T00:00:00Z', 'deleted_by': 'CASE-A'}])
    instance = {'id': 'fbi_family0001', 'family': {'facade': facade['resident_id'], 'router': ROUTER, 'steward': STEWARD,
                'members': [MEMBER, DELETED]}}
    definition = {'function_blocks': [instance]}
    def relay_targets(connection, facade_id):
        for block in definition['function_blocks']:
            family = block['family']
            if family['facade'] == facade_id:
                return family.get('members', [])
        return []
    monkeypatch.setattr(facade_members, 'read', relay_targets)
    monkeypatch.setattr(facade_members, 'read_many', lambda conn, ids: {
        item: relay_targets(conn, item) for item in ids if any(
            block['family']['facade'] == item for block in definition['function_blocks'])})
    def participants(connection, ids):
        return {block['id']: [*block['family'].get('members', []), block['family'].get('router'),
                              block['family'].get('steward')] for block in definition['function_blocks']
                if block['id'] in ids}
    monkeypatch.setattr(family_activity.roster, 'activity_participants', participants)
    mock_family_rosters(monkeypatch, lambda: definition['function_blocks'])
    return facade, repo, instance, definition


def put_state(repo, rid, work='idle', queued=0, closed=False):
    state = {'work_state': work, 'active_message_id': 'msg_0000000000000001' if work == 'running' else '',
             'queued_count': queued, 'intake_state': 'closed' if closed else 'open'}
    repo.set_state(rid, state)
    repo._fixture_activity_states[rid] = state


@pytest.mark.parametrize('worker', [MEMBER, ROUTER, STEWARD])
def test_family_activity_survives_a_completed_request_without_stop_permission(family, worker):
    """Family 全体运行与请求完成状态独立"""
    facade, repo, _, _ = family
    rid = facade['resident_id']
    request = 'msg_00000000000000f1'
    repo.set_input_state(rid, request, 'completed')
    put_state(repo, rid, closed=True)
    put_state(repo, worker, 'running', closed=True)
    with pytest.raises(KeyError):
        put_state(repo, DELETED, 'running', queued=10)
    assert repo.current_projection(DELETED)['state']['queued_count'] == 9
    raw = repo.current_state(rid)
    expected = {'work_state': 'running', 'running_count': 1, 'queued_count': 0}
    single = resident_protocol.get_resident_state(rid, 'CASE-A')
    batch = resident_protocol.get_resident_states([rid], 'CASE-A')['items'][0]
    compact = resident_protocol.get_resident_list_states([rid], 'CASE-A')['items'][0]
    conversation = resident_protocol.get_resident_conversation_snapshot(rid, 'CASE-A')
    assert single["resident_id"] == batch["resident_id"] == rid
    assert compact['state']['family_activity'] == expected
    assert compact['state']['work_state'] == 'idle'
    assert compact['state']['intake_state'] == 'closed'
    assert compact['cursor'] == batch['cursor']
    assert 'controls' not in compact and 'active_message_id' not in compact['state']
    for result in (single, batch, conversation):
        assert result['state']['family_activity'] == expected
        assert result['state']['work_state'] == 'idle'
        assert result['state']['active_message_id'] == ''
        assert result['state']['intake_state'] == 'closed'
        assert result['controls']['can_stop'] is False
    assert repo.current_state(rid) == raw
    assert repo.input_state(rid, request)['state'] == 'completed'


def test_family_activity_tracks_queue_idle_and_nested_members_once(family, monkeypatch):
    """Family 汇总排队、空闲、嵌套和回收站状态

    汇总只读成员是否存在和 Family 角色，不解析成员的 Workspace 路径。
    """
    facade, repo, instance, definition = family
    rid = facade['resident_id']
    record = repo.state_store.resident_record(INNER)
    record['family'] = {'role': 'facade', 'family_id': 'fbi_inner'}
    repo.state_store.put_resident_record(INNER, record)
    instance['family']['members'].append(INNER)
    definition['function_blocks'].append({'id': 'fbi_inner', 'family': {'facade': INNER, 'members': [MEMBER, rid]}})
    store = family_activity.get_lineage_data_store()
    def forbidden(ids):
        pytest.fail("Family display activity must not assemble Workspace records")

    monkeypatch.setattr(store, 'residents_by_id', forbidden)
    put_state(repo, MEMBER, 'running', queued=2)
    put_state(repo, ROUTER, 'running')
    assert repo.current_projection(DELETED)['state']['queued_count'] == 9
    def activity():
        return resident_protocol.read_resident_states([rid])[rid]['family_activity']
    assert activity() == {'work_state': 'running', 'running_count': 2, 'queued_count': 2}
    put_state(repo, MEMBER, 'queued', queued=2)
    put_state(repo, ROUTER)
    assert activity() == {'work_state': 'queued', 'running_count': 0, 'queued_count': 2}
    put_state(repo, MEMBER)
    assert activity() == {'work_state': 'idle', 'running_count': 0, 'queued_count': 0}
    put_state(repo, rid, 'queued', queued=1)
    assert activity() == {'work_state': 'queued', 'running_count': 0, 'queued_count': 1}


def test_unrelayed_member_state_changes_refresh_the_facade(family):
    """非转交任务的成员状态变化也刷新门面"""
    facade, _, _, _ = family
    for rid in (MEMBER, ROUTER, STEWARD):
        assert family_facade.projection_targets({'resident_id': rid, 'event_type': resident_conversation_records.STATE_CHANGED,
                                                'payload': {'state': {'work_state': 'running'}}}) == [facade['resident_id']]
    assert family_activity.projection_targets({'resident_id': MEMBER, 'event_type': resident_conversation_records.ACTIVITY_CHANGED}) == []
