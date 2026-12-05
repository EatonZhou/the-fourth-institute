"""Directory tasks retain the original allocation and release it after worker exit."""

import pytest

from management_common.directory.cleanup_store import DirectoryCleanupStore, current_kind
from management_common.tasks import store


def test_cancellation_waits_for_physical_worker_then_releases_claim(tmp_path, monkeypatch):
    queue = DirectoryCleanupStore()
    with queue.database.transaction() as conn:
        key = queue.enqueue(tmp_path/'hold',owner_id='scope',operation_id='old',actor='jane',connection=conn)
    def interrupt(path):
        raise RuntimeError('interrupted during cleanup')
    monkeypatch.setattr('management_common.directory.cleanup_store.remove_path', interrupt)
    with pytest.raises(RuntimeError, match='interrupted'):
        queue.advance(key)
    with queue.database.read() as conn:
        assert conn.execute(f'SELECT 1 FROM {queue.reservations} WHERE operation_id=%s',
                            ('cleanup-worker:'+key,)).fetchone()
    update = f"""UPDATE {queue.tasks} SET state='cancelled',ended_at=now(),lease_owner=NULL,
                 lease_until=NULL WHERE kind=%s AND task_id=%s"""
    with queue._worker_lease(key) as held, queue.database.transaction() as conn:
        assert held
        assert conn.execute(update,(current_kind(),key)).rowcount == 0
    with queue.database.transaction() as conn:
        assert conn.execute(update,(current_kind(),key)).rowcount == 1
        queue.assert_available(tmp_path/'hold',connection=conn)


def test_owner_scanner_executes_cleanup_and_records_expiry(tmp_path):
    from management_common.tasks.kinds import declaration
    from management_common.directory.cleanup_store import run_cleanup, expire_cleanup
    from management_portal.resources.business_tasks_runtime import Scanner

    queue = DirectoryCleanupStore()
    path = tmp_path / 'owned'
    path.mkdir()
    with queue.database.transaction() as conn:
        first = queue.enqueue(path, owner_id='scope', operation_id='first', actor='alice', connection=conn)
        second = queue.enqueue(tmp_path / 'unavailable', owner_id='scope', operation_id='second',
                               actor='alice', connection=conn)
        conn.execute(f'UPDATE {queue.tasks} SET deadline_at=now() WHERE task_id=%s', (second,))
    kind = current_kind()
    owner = declaration(kind).owner_service
    scanner = Scanner({kind: (run_cleanup,expire_cleanup)}, owner)
    for key, expired in ((first,False), (second,True)):
        with store.database().transaction() as conn:
            job = store.claim_one(conn,scanner.owner,kind,key,owner_service=owner,lease_seconds=30,expired=expired)
        scanner._work(job)
    assert not path.exists()
    rows = {row['cleanup_id']: row for row in queue.status(owner_id='scope')}
    assert rows[first]['status'] == 'completed'
    assert rows[second]['status'] == 'failed' and rows[second]['last_error']


@pytest.mark.parametrize('replace', [False,True])
def test_owner_recovers_only_the_original_reserved_allocation(tmp_path, monkeypatch, replace):
    from pathlib import Path
    from management_common.file.retention import temporary_directory

    # Simulate the original process exiting after committing the allocation's
    # cleanup and before it can run its low-latency attempt.
    with monkeypatch.context() as patch:
        patch.setattr(DirectoryCleanupStore,'run_reserved',lambda *args,**kwargs: None)
        with temporary_directory(prefix='reserved-', dir=tmp_path) as name:
            path = Path(name)
    queue = DirectoryCleanupStore()
    row, = queue.status()
    if replace:
        path.rename(tmp_path/'original')
        path.mkdir()
    outcome = queue.advance(row['cleanup_id'])
    assert path.exists() == replace
    assert outcome['status'] == ('retry' if replace else 'completed')
