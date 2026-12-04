"""Historical conversion and filesystem exclusion under generic task cancellation."""
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
import pytest

from management_common.directory.cleanup_store import DirectoryCleanupStore, current_kind
from management_common.tasks import store
from scripts.migrations.unified_tasks_directory import migrate, table


def test_conversion_keeps_receipts_and_retries_and_can_be_repeated():
    old = table('directory_lifecycle', 'cleanup')
    pending = table('resource_registry', 'file_change_intents')
    tau = table('tau_cleanup', 'input_cancellations')
    tasks = table('business_tasks', 'tasks')
    with psycopg.connect(store.database().dsn, row_factory=dict_row) as connection:
        connection.execute(f"""CREATE TABLE {old} (cleanup_id text PRIMARY KEY,owner_id text,operation_id text,
            location text,actor text,preserved_locations jsonb,created_at timestamptz,available_at timestamptz,
            completed_at timestamptz,attempts int,last_error text)""")
        connection.execute(f"""INSERT INTO {old} VALUES
            ('cleanup-old','script_run_1','expire:script_run_1','features:old','jane','[]',
             '2025-01-01','2025-01-02','2025-01-03T00:00:00Z',4,''),
            ('cleanup-wait','testrun_1','test-end:t','features:wait','jane','["features:wait/keep"]',
             '2025-02-01','2025-02-02',NULL,2,'file busy')""")
        connection.execute(f"""CREATE TABLE {pending} (change_id text,resource_id text,change jsonb,
            file_identity jsonb,admitted_at timestamptz,error text)""")
        connection.execute(f"""INSERT INTO {pending} VALUES ('publication','obj',
            '{{"change_id":"publication","resource_id":"obj","actor":"jane"}}','[1,2,3]',now(),'bad inode')""")
        connection.execute(f'CREATE SCHEMA {tau.split(".")[0]}')
        connection.execute(f"""CREATE TABLE {tau} (message_id text,resident_id text,run_id text,
            case_id text,status text,reason text)""")
        connection.execute(f"INSERT INTO {tau} VALUES ('accepted','resident-x','run','case','completed','')")
        for kind, identifier in [('resource-file-change','publication'), ('tau-input-cancellation','accepted')]:
            store.enqueue(connection, kind=kind, task_id=identifier, payload={})
        assert migrate(connection) == {'directory_cleanup': 2, 'file_change_intents': 1, 'tau_cancellations': 1}
        rows = {r['task_id']: r for r in connection.execute(f'SELECT * FROM {tasks}')}
        receipt = rows['cleanup-old']
        assert (receipt['kind'],receipt['owner_service'],receipt['subject'],receipt['actor']) == (
            'directory-cleanup.society','SocietyService','script_run_1','jane')
        assert receipt['state'] == 'succeeded' and receipt['attempts'] == 4
        assert receipt['ended_at'] == datetime(2025,1,3,tzinfo=timezone.utc)
        waiting = rows['cleanup-wait']
        assert waiting['state'] == 'queued' and waiting['last_error'] == 'file busy'
        assert waiting['payload']['preserved_locations'] == ['features:wait/keep']
        assert rows['publication']['state'] == 'failed' and rows['publication']['last_error'] == 'bad inode'
        assert rows['accepted']['payload']['resident_id'] == rows['accepted']['subject'] == 'resident-x'
        assert rows['accepted']['state'] == 'succeeded'
        for source in (old,pending,tau):
            assert connection.execute('SELECT to_regclass(%s) AS rel',(source,)).fetchone()['rel'] is None
        assert migrate(connection) == {}


def test_conflicting_publication_keeps_source_transactionally():
    pending = table('resource_registry', 'file_change_intents')
    with psycopg.connect(store.database().dsn, row_factory=dict_row) as connection:
        connection.execute(f"""CREATE TABLE {pending} (change_id text,resource_id text,change jsonb,
            file_identity jsonb,admitted_at timestamptz,error text)""")
        connection.execute(f"INSERT INTO {pending} VALUES ('unmatched','subject','{{}}','[]',now(),NULL)")
        with pytest.raises(ValueError,match='Unmatched'), connection.transaction():
            migrate(connection)
        assert connection.execute(f'SELECT change_id FROM {pending}').fetchone()['change_id'] == 'unmatched'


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
