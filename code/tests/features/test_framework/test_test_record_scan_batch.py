"""Test恢复单次真值扫描与清理回执批量提交保持崩溃恢复语义。

:design: decision_8273271b67b1


:module: platform.core
"""
import os

import pytest

from management_portal.features.test_framework import records as module
from management_portal.features.test_framework.records import RunRecords, RunCoordinator


def test_identical_cleanup_failure_retries_without_rewriting_history(tmp_path,monkeypatch):
    """相同清理失败继续重试和报告，但不重复扩写错误或改写相同详情及索引。"""
    store=RunRecords(tmp_path);key=make(store,'passed')
    receipt={'status':'error','errors':['domain unavailable']};attempts=[]
    monkeypatch.setattr(store,'_cleanup_receipt',lambda k:attempts.append(k) or receipt)
    first=store.finish_pending_cleanup();record=store.get(key)
    assert first['updated']==[key] and first['errors']==receipt['errors']
    writes=[]
    monkeypatch.setattr(store,'_write',lambda *_:writes.append('record'))
    second=store.finish_pending_cleanup()
    assert second=={'updated':[],'errors':['domain unavailable']}
    assert attempts==[key,key] and writes==[]
    assert store.get(key)==record


def test_cleanup_failure_rolls_back_both_record_and_summary(tmp_path, monkeypatch):
    """回执事务中断时详情和摘要一起回滚，重试只记录一次错误。"""
    store = RunRecords(tmp_path)
    key = make(store, 'passed')
    monkeypatch.setattr(store, '_cleanup_receipt', lambda _: {'status':'error','errors':['still unavailable']})
    write = store._write
    def fail(*args):
        write(*args)
        raise OSError('commit interrupted')
    monkeypatch.setattr(store, '_write', fail)
    with pytest.raises(OSError, match='commit interrupted'):
        store.finish_pending_cleanup()
    assert store.get(key)['status'] == store.recent_summaries()[0]['status'] == 'passed'
    monkeypatch.setattr(store, '_write', write)
    assert store.finish_pending_cleanup()['updated'] == [key]
    assert store.get(key)['status'] == store.recent_summaries()[0]['status'] == 'error'
    assert store.get(key)['error'] == 'still unavailable'


def test_cleanup_keeps_new_receipt_without_duplicate_current_error(tmp_path,monkeypatch):
    """回收文件回执变化仍保存，而连续相同域错误不重复追加，原失败保留。"""
    store=RunRecords(tmp_path);key=make(store,'failed')
    store._mutate(key,lambda r:r.update(error='original case failure'))
    receipts=iter([{'status':'error','errors':['owner down'],'files':[]},
                   {'status':'error','errors':['owner down'],'files':[{'status':'completed'}]},
                   {'status':'error','errors':['different error'],'files':[]},
                   {'status':'complete','errors':[]}])
    monkeypatch.setattr(store,'_cleanup_receipt',lambda _:next(receipts))
    store.finish_cleanup(key);store.finish_cleanup(key)
    assert store.get(key)['error']=='original case failure；owner down'
    assert store.get(key)['resource_cleanup']['files']==[{'status':'completed'}]
    store.finish_cleanup(key);store.finish_cleanup(key)
    assert store.get(key)['status']=='error'
    assert store.get(key)['error']=='original case failure；owner down；different error'


def make(store,status='queued',tau=False,cleanup=None):
    plan={'executable':True,'selected':[{}],**({'campaign':'tau'} if tau else {})}
    key=store.create(plan,'alice')['run_id']
    store._mutate(key,lambda r:r.update(status=status,executor={**module.process_identity(),'pid':999999999},
        **({'resource_cleanup':cleanup} if cleanup else {})))
    return key


def test_recovery_separates_local_and_tau_ownership(tmp_path):
    """无主本地运行关闭，TAU 与排队任务继续等待接管。"""
    store=RunRecords(tmp_path)
    local=make(store,'running'); tau=make(store,'running',tau=True); queued=make(store)
    launched=[]
    owner=RunCoordinator(store,tmp_path/'artifacts',launch=launched.append)
    assert set(owner.recover())=={tau,queued}
    assert store.get(local)['status']=='error'
    assert {r['run_id']:r['status'] for r in store.recent_summaries()}=={local:'error',tau:'running',queued:'queued'}


def test_recovery_keeps_live_legacy_pid_and_selected_scope(tmp_path,monkeypatch):
    """旧PID仍存活时不重放；指定Run只读取指定详情。"""
    store=RunRecords(tmp_path)
    live=make(store,'running');other=make(store,'running')
    def legacy(r):r.pop('executor',None);r.update(executor_pid=os.getpid(),recovery_pending=True)
    store._mutate(live,legacy)
    owner=RunCoordinator(store,tmp_path/'artifacts',launch=lambda _:pytest.fail('live legacy re-launched'))
    assert owner.recover({live})==[]
    assert store.get(live)['status']=='running' and store.get(live)['recovery_pending']
    assert store.get(other)['status']=='running'


def test_recovery_preserves_unverifiable_executor(tmp_path):
    """不完整执行身份属于未知，不得将未知当作进程死亡重放。"""
    store=RunRecords(tmp_path);key=make(store,'running')
    store._mutate(key,lambda r:r.update(executor={'pid':999999999}))
    owner=RunCoordinator(store,tmp_path/'artifacts',launch=lambda _:pytest.fail('unknown owner replayed'))
    assert owner.recover()==[] and store.get(key)['status']=='running'


def test_pending_cleanup_skips_complete_and_active(tmp_path,monkeypatch):
    """维护只重试未完整收尾的终态。"""
    from management_portal.features.test_framework import run_cleanup
    store=RunRecords(tmp_path)
    first=make(store,'passed');second=make(store,'error');active=make(store,'running')
    complete=make(store,'passed',cleanup={'status':'complete','errors':[]})
    calls=[]
    def finish(k):calls.append(k);return {'status':'complete','errors':[]}
    monkeypatch.setattr(run_cleanup,'finish_run',finish)
    result=store.finish_pending_cleanup()
    assert set(calls)=={first,second} and result['errors']==[]
    assert store.get(active)['status']=='running' and store.get(complete)['resource_cleanup']['status']=='complete'
    store.finish_pending_cleanup()
    assert len(calls)==2


def test_cleanup_commit_merges_current_record_and_ignores_deleted_or_active(tmp_path,monkeypatch):
    """域清理不持有行锁；回执提交时重新核对真值，保留并行更新。"""
    from management_portal.features.test_framework import run_cleanup
    store=RunRecords(tmp_path)
    keep=make(store,'passed');gone=make(store,'passed');active=make(store,'passed')
    def finish(key):
        # Re-enter through another owner while domain cleanup is outside the lock.
        peer=RunRecords(store.state_root)
        if key==keep:peer._mutate(key,lambda r:r.update(note='parallel write'))
        if key==gone:peer.delete_many([key])
        if key==active:peer._mutate(key,lambda r:r.update(status='running'))
        return {'status':'complete','errors':[]}
    monkeypatch.setattr(run_cleanup,'finish_run',finish)
    result=store.finish_pending_cleanup()
    assert result['updated']==[keep]
    assert store.get(keep)['note']=='parallel write'
    assert store.get(active)['status']=='running' and 'resource_cleanup' not in store.get(active)
    with pytest.raises(KeyError):store.get(gone)


def test_pending_cleanup_persists_domain_exception_and_continues(tmp_path,monkeypatch):
    """单个域清理失败记录原错误并继续其余收尾，已完成回执不再执行。"""
    from management_portal.features.test_framework import run_cleanup
    store=RunRecords(tmp_path);bad=make(store,'passed');good=make(store,'passed')
    def finish(k):
        if k==bad:raise RuntimeError('cleanup fixture error')
        return {'status':'complete','errors':[]}
    monkeypatch.setattr(run_cleanup,'finish_run',finish)
    result=store.finish_pending_cleanup()
    assert result['errors']==['cleanup fixture error']
    assert store.get(bad)['status']=='error' and store.get(good)['resource_cleanup']['status']=='complete'
