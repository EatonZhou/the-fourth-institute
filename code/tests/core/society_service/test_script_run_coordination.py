"""Script coordination selects work, not retained historical output.

:design: decision_8b510cbd9c58


:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from management_portal.society_service.script_runs import store, worker, service, runtime, events


def add(identifier, **values):
    return store.admit({'script_run_id': identifier, 'lineage_id': 'lineage_aaaaaaaaaaaa',
        'started_at': service.now(), 'status': 'running', 'notified': False, **values})[0]


def test_task_claims_skip_terminal_native_results_and_preserve_notifications():
    from management_common.tasks import store as work
    from management_portal.society_service.script_runs import tasks
    add('live')
    add('done', status='succeeded', notified=True, finished_at=service.now())
    with store.domain().transaction() as c:
        claim = dict(owner_service="SocietyService", lease_seconds=30)
        assert work.claim_one(c, "worker", tasks.RUN, "live", **claim)
        assert not work.claim_one(c, "other", tasks.RUN, "live", **claim)
        assert not work.claim_one(c, "worker", tasks.RUN, "done", **claim)
        assert not work.claim_one(c, "worker", tasks.DELIVERY, "done", **claim)


def test_failed_notification_retries_but_notified_history_does_not(monkeypatch, tmp_path):
    """结果通知失败时下次重试，已通知的运行不再重复通知"""
    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path)
    add('done', status='succeeded', finished_at=service.now())
    calls = []
    monkeypatch.setattr(service, 'revoke', lambda _: None)
    def publish(record):
        calls.append(record['script_run_id'])
        if len(calls) == 1:
            raise ConnectionError('temporary service outage')
    monkeypatch.setattr(events, 'publish', publish)
    with pytest.raises(ConnectionError):
        worker.deliver('done', {})
    assert not store.get('done')['notified']
    worker.deliver('done', {})
    worker.deliver('done', {})
    assert calls == ['done', 'done'] and store.get('done')['notified']


def test_filtered_list_and_concurrent_idempotent_admission():
    """相同准入键的并发提交只创建一个运行，运行列表按 Lineage 和状态过滤分页"""
    record = {'script_run_id': 'once', 'lineage_id': 'lineage_aaaaaaaaaaaa',
              'started_at': service.now(), 'status': 'running', 'admission': 'same'}
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda n: store.admit({**record, 'script_run_id': str(n)}), range(6)))
    assert sum(kind == 'created' for _, kind in results) == 1
    for n in range(8):
        add(f'other{n}', lineage_id='lineage_bbbbbbbbbbbb', status='succeeded', notified=True)
    result = store.list_runs({'lineage_id': 'lineage_bbbbbbbbbbbb', 'status': 'succeeded', 'limit': 3})
    assert result['total'] == 8 and len(result['runs']) == 3


def test_cancel_preserves_completed_result_and_run_row_is_unlocked_during_stop(monkeypatch, tmp_path):
    """取消时脚本已写出成功结果则保留该结果，停止期间运行记录不被锁住"""
    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path)
    monkeypatch.setattr(service, 'revoke', lambda _: None)
    add('cancel', unit='test')
    root = tmp_path / 'cancel'
    root.mkdir()
    def stop(*args, **kwargs):
        with store.edit('cancel') as row:
            assert row['cancel_requested']
        (root / 'result.json').write_text(json.dumps({'status': 'succeeded', 'finished_at': service.now()}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(service.process_runtime, 'run_process', stop)
    assert service.cancel('cancel', 'sample_admin', lineage_id='lineage_aaaaaaaaaaaa')['status'] == 'succeeded'


def test_cancel_attempt_waits_for_native_launch_and_delivers_only_after_confirmation(monkeypatch,tmp_path):
    from management_common.tasks import store as queue
    from management_portal.resources.business_tasks_runtime import Scanner
    from management_portal.society_service.script_runs import tasks

    monkeypatch.setattr(runtime, 'RUN_ROOT', tmp_path)
    add('stop', caller_id='alice', unit='portal-script-stop')
    attempts = iter([False, True])
    monkeypatch.setattr(service, '_stop_run', lambda *args: next(attempts))
    monkeypatch.setattr(service, 'revoke', lambda *args: None)
    scanner = Scanner({tasks.RUN:(worker.reconcile,worker.expire_run,worker.reconcile)}, "SocietyService")
    for n in range(2):
        with store.domain().transaction() as c:
            if n == 0:
                queue.request_cancel(c,tasks.RUN,'stop')
            else:
                assert queue.read_task(c,tasks.RUN,'stop')['state'] == 'queued'
                assert queue.read_task(c,tasks.DELIVERY,'stop') is None
                c.execute(f"UPDATE {tasks.table()} SET next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                          (tasks.RUN,'stop'))
            job = queue.claim_one(c,scanner.owner,tasks.RUN,'stop',owner_service='SocietyService',lease_seconds=30)
        scanner._work(job)
    with store.domain().read() as c:
        assert queue.read_task(c,tasks.RUN,'stop')['state'] == 'cancelled'
        assert queue.read_task(c,tasks.DELIVERY,'stop')['state'] == 'queued'
    assert store.get('stop')['status'] == 'cancelled'


def test_live_script_observation_backs_off_by_claim_age(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service.script_runs import worker
    record = {"status": "running", "started_at": datetime.now(timezone.utc).isoformat()}
    monkeypatch.setattr(worker.store, "get", lambda task: record)
    monkeypatch.setattr(worker.runtime, "RUN_ROOT", tmp_path)
    for n, delay in [(1, 2), (3, 8), (50000, 256)]:
        with attempt_scope({"attempts": n}):
            assert worker.reconcile("test", {}) == delay
