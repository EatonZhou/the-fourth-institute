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
