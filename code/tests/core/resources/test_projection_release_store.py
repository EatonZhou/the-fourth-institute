import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.directory.registrations import request_projection_release,PROJECTION_RELEASES
from management_portal.workbench import resource_lifecycle as consumer


def test_enqueue_rollback_retry_original_actor_and_success(monkeypatch):
    store=get_registry_store();rid='paper_projection'
    with pytest.raises(RuntimeError):
        with store.database.transaction() as c:
            request_projection_release(rid,actor='original',connection=c)
            raise RuntimeError('rollback')
    assert store.get(PROJECTION_RELEASES,rid) is None
    with store.database.transaction() as c:
        request_projection_release(rid,actor='original',connection=c)
        request_projection_release(rid,actor='replacement',connection=c)
    with store.database.read() as c:
        assert c.execute('SELECT count(*) FROM projection_release_records').fetchone()[0]==1
        assert not c.execute('SELECT 1 FROM registry_documents WHERE collection=%s',(PROJECTION_RELEASES,)).fetchone()
    seen=[]
    def denied(resource_id,*,actor):seen.append(actor);raise PermissionError('denied')
    monkeypatch.setattr(consumer,'release_resource',denied)
    worker=consumer.ResourceProjectionCleanup();result=worker.run_pending(resource_ids=[rid])
    assert result[0]['status']=='retry'
    row=store.get(PROJECTION_RELEASES,rid)
    assert row['actor']=='original' and row['attempts']==1 and row['error_code']=='instruction.forbidden'
    monkeypatch.setattr(consumer,'release_resource',lambda resource_id,*,actor:seen.append(actor))
    assert worker.run_pending(resource_ids=[rid])[0]['status']=='completed'
    assert seen==['original','original'] and store.get(PROJECTION_RELEASES,rid) is None


def test_two_consumers_serialize_without_holding_registry_transaction(monkeypatch):
    store=get_registry_store();rid='paper_concurrent'
    with store.database.transaction() as c:request_projection_release(rid,actor='actor',connection=c)
    held,release=threading.Event(),threading.Event();calls=[]
    def effect(resource_id,*,actor):
        calls.append((resource_id,actor));held.set();assert release.wait(3)
    monkeypatch.setattr(consumer,'release_resource',effect)
    with ThreadPoolExecutor(2) as pool:
        one=pool.submit(consumer.ResourceProjectionCleanup().run_pending,resource_ids=[rid]);assert held.wait(2)
        two=pool.submit(consumer.ResourceProjectionCleanup().run_pending,resource_ids=[rid])
        # Effects are outside the registry transaction: another enqueue commits.
        with store.database.transaction() as c:request_projection_release('paper_other',actor='other',connection=c)
        release.set();assert one.result(3)[0]['status']=='completed';assert two.result(3)==[]
    assert calls==[(rid,'actor')]


def test_bounded_recovery_retries_older_failures_amid_new_arrivals(monkeypatch):
    store = get_registry_store()
    worker = consumer.ResourceProjectionCleanup()
    original = 'paper_z_old'
    calls = []

    def enqueue(resource_id):
        with store.database.transaction() as connection:
            request_projection_release(resource_id, actor='owner', connection=connection)

    def intermittent(resource_id, *, actor):
        calls.append((resource_id, actor))
        if resource_id == original and calls.count((original, actor)) <= 2:
            raise RuntimeError('temporarily unavailable')

    monkeypatch.setattr(consumer, 'release_resource', intermittent)
    enqueue(original)
    enqueue('paper_a_already_waiting')
    assert worker.run_pending(resource_ids=[original])[0]['status'] == 'retry'

    # Work queued before the retry keeps its turn. Later arrivals go behind it.
    enqueue('paper_b_new')
    assert worker.run_pending(limit=1)[0]['resource_id'] == 'paper_a_already_waiting'
    result, = consumer.ResourceProjectionCleanup().run_pending(limit=1)
    assert result['resource_id'] == original
    assert (result['status'], result['attempts']) == ('retry', 2)
    enqueue('paper_c_newer')
    assert worker.run_pending(limit=1)[0]['resource_id'] == 'paper_b_new'
    assert worker.run_pending(limit=1) == [{'resource_id': original, 'status': 'completed'}]
    assert [row['resource_id'] for row in worker.pending()] == ['paper_c_newer']
