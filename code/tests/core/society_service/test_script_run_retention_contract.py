"""脚本历史与产物独立到期，租约协调器按分钟有界维护。

:design: decision_8b510cbd9c58


:module: platform.core
"""
from datetime import timedelta

import pytest

from management_portal.society_service.script_runs import runtime, store
from management_common.directory.cleanup_store import get_directory_cleanup_store


def add(identifier, end, *, status='succeeded', notified=True):
    return store.admit({'script_run_id': identifier, 'status': status, 'notified': notified,
                       'started_at': end.isoformat(), 'finished_at': end.isoformat()})[0]


def test_record_deletion_keeps_permanent_task_and_requires_delivery(tmp_path, monkeypatch):
    from management_common.tasks.store import read_task
    from management_portal.society_service.script_runs import tasks
    monkeypatch.setattr(runtime,"RUN_ROOT",tmp_path)
    with store.domain().transaction() as c:
        now=c.execute('SELECT CURRENT_TIMESTAMP').fetchone()[0]
        add('old', now-timedelta(days=61))
        add('boundary', now-timedelta(days=60))
        add('undelivered', now-timedelta(days=100), notified=False)
        for identifier in ('boundary','undelivered'):
            assert not store.delete_expired(identifier)
        assert store.delete_expired('old')
        assert store.get('old') is None
        assert read_task(c,tasks.RUN,'old')['state'] == 'succeeded'


def test_background_files_expire_at_seven_days_without_removing_history(tmp_path, monkeypatch):
    """七天产物独立清理，未通知与已通知的六十天内记录都继续可读。"""
    monkeypatch.setattr(runtime,'RUN_ROOT',tmp_path)
    with store.domain().transaction() as c:
        now = c.execute('SELECT CURRENT_TIMESTAMP').fetchone()[0]
        for identifier,age,status,notified in [
            ('delivered',7,'succeeded',True),('undelivered',8,'failed',False),
            ('young',6,'succeeded',True),('running',100,'running',False)]:
            add(identifier,now-timedelta(days=age),status=status,notified=notified)
            (tmp_path/identifier).mkdir()
        for identifier in ('delivered','undelivered'):
            assert store.expire_artifacts(identifier)
        for identifier in ('young','running'):
            assert not store.expire_artifacts(identifier)
    for identifier in ('delivered','undelivered'):
        get_directory_cleanup_store().advance_owner(identifier)
    assert not (tmp_path/'delivered').exists() and not (tmp_path/'undelivered').exists()
    assert (tmp_path/'young').exists() and (tmp_path/'running').exists()
    assert store.get('delivered') is not None and store.get('undelivered') is not None


def test_record_delete_rolls_back_when_cleanup_intent_fails(tmp_path, monkeypatch):
    """目录清理意图不能持久化时，业务历史删除必须回滚。"""
    from management_common.directory import retention as directory_retention
    monkeypatch.setattr(runtime,'RUN_ROOT',tmp_path)
    with store.domain().read() as c:
        now=c.execute('SELECT CURRENT_TIMESTAMP').fetchone()[0]
    add('old',now-timedelta(days=61))
    def fail(*a,**kw):
        raise RuntimeError('cleanup intent unavailable')
    monkeypatch.setattr(directory_retention,'enqueue_directory_cleanup',fail)
    with pytest.raises(RuntimeError,match='cleanup intent unavailable'):
        store.delete_expired('old')
    assert store.get('old') is not None


def test_overdue_retention_acknowledges_success_after_removing_delivered_result(tmp_path, monkeypatch):
    from management_common.tasks import store as queue
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service.script_runs import tasks, worker

    monkeypatch.setattr(runtime, "RUN_ROOT", tmp_path)
    with store.domain().read() as c:
        expired_at = c.execute("SELECT now()-interval '80 days' AS old").fetchone()["old"]
    add("late", expired_at)
    with store.domain().transaction() as c:
        job = queue.claim_one(c, "retainer", tasks.RETENTION, "late", owner_service="SocietyService",
                              lease_seconds=30, expired=True)
    with attempt_scope(job):
        worker.expire_retention("late", {}, "past retention deadline")
    assert store.get("late") is None
    with store.domain().read() as c:
        assert queue.read_task(c, tasks.RETENTION, "late")["state"] == "succeeded"
        assert queue.read_task(c, tasks.RUN, "late")["ended_at"] == expired_at
