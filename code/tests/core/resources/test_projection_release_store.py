import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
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
    enqueued_at = store.get(PROJECTION_RELEASES, rid)["enqueued_at"]
    assert datetime.fromisoformat(enqueued_at).utcoffset() is not None
    seen=[]
    def denied(resource_id,*,actor):seen.append(actor);raise PermissionError('denied')
    monkeypatch.setattr(consumer,'release_resource',denied)
    worker=consumer.ResourceProjectionCleanup();result=worker.run_pending(resource_ids=[rid])
    assert store.get(PROJECTION_RELEASES, rid)["enqueued_at"] == enqueued_at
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


def test_legacy_release_migration_and_expiry_are_fenced_by_incarnation(monkeypatch):
    from management_portal.workbench import durable_tasks as handlers
    registry = get_registry_store()
    rid = 'paper_0123456789ab'
    with registry.writer(PROJECTION_RELEASES) as writer:
        writer.put(PROJECTION_RELEASES, rid, dict(resource_id=rid, actor='owner', attempts=0, error=''))
    handlers.migrate()
    first = registry.get(PROJECTION_RELEASES, rid)['task_id']
    handlers.migrate()
    calls = []
    monkeypatch.setattr(consumer, 'release_resource', lambda rid, *, actor: calls.append((rid, actor)))
    assert handlers.run_release(first, {'resource_id': rid}) is None
    with registry.database.transaction() as connection:
        request_projection_release(rid, actor='second', connection=connection)
    handlers.expire_release(first, {'resource_id': rid}, 'old')
    handlers.run_release(first, {'resource_id': rid})
    second = registry.get(PROJECTION_RELEASES, rid)
    assert second['task_id'] != first and 'status' not in second
    handlers.expire_release(second['task_id'], {'resource_id': rid}, 'deadline')
    handlers.expire_release(second['task_id'], {'resource_id': rid}, 'other')
    assert registry.get(PROJECTION_RELEASES, rid)['error'] == 'deadline'
    assert calls == [(rid, 'owner')]


def test_leased_consumer_drains_more_than_a_retention_batch(monkeypatch):
    from management_portal.resources import business_tasks_store as tasks
    from management_portal.resources.business_tasks_runtime import Scanner
    from management_portal.workbench import durable_tasks
    tasks.install()
    store = get_registry_store()
    with store.database.transaction() as connection:
        for i in range(101):
            request_projection_release(f'paper_{i:012x}', actor='owner', connection=connection)
    observed = []
    monkeypatch.setattr(consumer, 'release_resource', lambda rid, *, actor: observed.append((rid, actor)))
    scanner = Scanner({durable_tasks.RELEASE: (durable_tasks.run_release, durable_tasks.expire_release)})
    while True:
        with scanner.database.transaction() as connection:
            assert tasks.elect(connection, scanner.owner, 30, owner_service=scanner.owner_service)
            jobs = tasks.claim(connection, scanner.owner, scanner.handlers, expired=False, limit=8,
                               lease_seconds=30, owner_service=scanner.owner_service)
            if not jobs:
                tasks.release_scanner(connection, scanner.owner, owner_service=scanner.owner_service)
        if not jobs:
            break
        for job in jobs:
            scanner._work(job)
    assert len(set(observed)) == 101 and not consumer.ResourceProjectionCleanup().pending()
    with scanner.database.read() as db:
        assert db.execute("SELECT count(*) FROM tasks WHERE kind=%s AND state='succeeded'",
                          (durable_tasks.RELEASE,)).fetchone()[0] == 101
