"""Registration facts have one transition owner, even through legacy snapshots.

:module: resident.identity
:importance: P1
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest

from tests.support.directory_fixture_support import directory_owners  # noqa: F401
from tests.support.canonical_domain_fixture import canonical_projection
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.resident import catalog

RID = 'resident_123456abcdef'


def seed(state='resource_pending'):
    canonical_projection(RID, registration_state=state)
    store = get_lineage_data_store()
    record = store.resident_record(RID)
    store.enqueue_resident_resource_projection(RID, record)
    return store, record


@pytest.mark.usefixtures('directory_owners')
@pytest.mark.parametrize('current,supplied', [
    ('resource_pending', 'ready'), ('resource_pending', 'initializing'),
    ('ready', 'initializing'), ('ready', 'resource_pending'),
    ('initializing', 'ready'), ('initializing', 'resource_pending'),
    ('resource_pending', None), ('resource_pending', 'missing'),
])
def test_existing_registration_state_is_not_authored_by_snapshot(current, supplied):
    store, record = seed(current)
    payload = {**record, 'last_error': 'new observation'}
    if supplied == 'missing':
        payload.pop('registration_state')
    else:
        payload['registration_state'] = supplied
    store.put_resident_record(RID, payload)
    after = store.resident_record(RID)
    assert after['registration_state'] == current
    assert after['last_error'] == 'new observation'
    assert catalog.registration_ready(after) is (current == 'ready')
    claims = store.claim_resident_resource_projections(resident_id=RID)
    assert claims[0]['payload']['registration_state'] == current


@pytest.mark.usefixtures('directory_owners')
def test_ack_is_only_promotion_and_old_claim_cannot_complete_new_work():
    store, pending = seed()
    old = store.claim_resident_resource_projections(resident_id=RID)
    store.put_resident_record(RID, {**pending, 'registration_state': 'ready', 'title': 'new'})
    assert store.complete_resident_resource_projections(old)['completed'] == 0
    assert store.resident_record(RID)['registration_state'] == 'resource_pending'
    fresh = store.claim_resident_resource_projections(resident_id=RID)
    assert store.complete_resident_resource_projections(fresh)['ready_resident_ids'] == [RID]
    assert store.complete_resident_resource_projections(fresh)['completed'] == 0
    store.put_resident_record(RID, {**pending, 'registration_state': 'initializing'})
    assert store.resident_record(RID)['registration_state'] == 'ready'
    assert not store.resident_resource_projection_pending(RID)


@pytest.mark.usefixtures('directory_owners')
def test_ack_commit_serializes_late_snapshot_and_rollback_restores_pending(record_property):
    store, pending = seed()
    claims = store.claim_resident_resource_projections(resident_id=RID)
    with pytest.raises(RuntimeError, match='rollback'):
        with store.database.transaction():
            store.complete_resident_resource_projections(claims)
            raise RuntimeError('rollback')
    assert store.resident_record(RID)['registration_state'] == 'resource_pending'
    assert store.resident_resource_projection_pending(RID)
    started = Event()
    backend = []
    def late_save():
        with store.database.transaction() as connection:
            backend.append(connection.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid'])
            started.set()
            store.put_resident_record(RID, {**pending, 'registration_state': 'initializing', 'last_error': 'late'})
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.database.transaction():
            store.complete_resident_resource_projections(claims)
            future = pool.submit(late_save)
            assert started.wait(2)
            deadline = monotonic() + 3
            waiting = False
            while monotonic() < deadline:
                with store.database.read() as connection:
                    waiting = connection.execute('SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=%s AND NOT granted) AS waiting', (backend[0],)).fetchone()['waiting']
                if waiting:
                    break
                sleep(.01)
            assert waiting, 'late writer must actually wait for the uncommitted ACK'
            record_property('postgres_ungranted_lock_observed', True)
            assert not future.done()
        future.result(timeout=5)
    after = store.resident_record(RID)
    assert after['registration_state'] == 'ready'
    assert after['last_error'] == 'late'


@pytest.mark.usefixtures('directory_owners')
def test_invalid_state_and_deleted_identity_still_rejected():
    store, pending = seed()
    with pytest.raises(ValueError, match='registration_state'):
        store.put_resident_record(RID, {**pending, 'registration_state': 'unknown'})
    assert store.resident_record(RID)['registration_state'] == 'resource_pending'
    store.remove_residents([{'resident_id': RID, 'deleted_at': '2026-11-30T10:00:00Z', 'deleted_by': 'fixture'}])
    claims = store.claim_resident_resource_projections(resident_id=RID)
    assert store.complete_resident_resource_projections(claims)['ready_resident_ids'] == []
    with pytest.raises(PermissionError, match='deleted identity'):
        store.put_resident_record(RID, {**pending, 'registration_state': 'ready'})
    assert store.resident_record(RID, include_deleted=True)['deleted_at']


@pytest.mark.usefixtures('directory_owners')
def test_save_notifications_use_committed_registration_owner(monkeypatch):
    from management_portal.society_service import changes
    from management_portal.society_service.resident import record_domain
    store, pending = seed()
    events = []
    monkeypatch.setattr(changes, 'resident_changed', lambda *a, **kw: events.append((a, kw)))
    incoming = {**pending, 'registration_state': 'ready', 'last_error': 'still pending'}
    record_domain.save_resident_record(incoming)
    assert incoming['registration_state'] == 'resource_pending'
    assert events == []
    claim = store.claim_resident_resource_projections(resident_id=RID)
    store.complete_resident_resource_projections(claim)
    old = {**pending, 'registration_state': 'initializing', 'last_error': 'now ready'}
    record_domain.save_resident_record(old)
    assert old['registration_state'] == 'ready'
    assert any(a[0] == RID for a, kw in events)
