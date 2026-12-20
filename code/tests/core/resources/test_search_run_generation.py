"""
:module: resource.index-search
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from management_portal.resources import semantic_search_jobs; from management_common.tasks import business_tasks; from management_portal.society_service.runtime import shared_search_adapter
from management_portal.society_service.runtime.context_task_handlers import run_search
from management_portal.resources.semantic_search_runs import SearchRunSuperseded


@pytest.fixture(params=['knowledge', 'paper'])
def jobs(request, monkeypatch):
    surface = request.param
    monkeypatch.setattr(semantic_search_jobs, 'publish_projection_change', Mock())
    starter = semantic_search_jobs.start_task
    launch = Mock(side_effect=lambda job: job)
    monkeypatch.setattr(semantic_search_jobs, 'start_task', launch)
    delegate = Mock()
    monkeypatch.setattr(shared_search_adapter, 'run_search_job', delegate)
    return SimpleNamespace(
        surface=surface,
        start=lambda payload: semantic_search_jobs.start_search(surface, payload, actor='alice'),
        refresh=lambda search_id: semantic_search_jobs.refresh_search(surface, {'search_id': search_id}, actor='alice'),
        delete=lambda search_id: semantic_search_jobs.delete_search(surface, {'search_id': search_id}, actor='alice'),
        setter=lambda search_id, patch, **kwargs: semantic_search_jobs.set_search(surface, search_id, patch, **kwargs),
        getter=lambda search_id: semantic_search_jobs.search_by_id(surface, search_id),
        starter=starter,
        worker=lambda search_id, generation: run_search(f'{search_id}:{generation}',{'surface':surface,'search_id':search_id,'run_generation':generation}),
        delegate=delegate, launch=launch,
    )


def new_job(jobs):
    public = jobs.start({'query': 'fixture query', 'run_generation': 99,
                         'created_by': 'bob', 'surface': 'wall', 'execution_profile': {'provider': 'forged'}})
    return jobs.getter(public['search_id'])


def test_new_job_owns_generation_creator_and_surface(jobs):
    """新建检索的代次、创建者和页面由服务端设定，忽略请求中伪造的字段"""
    job = new_job(jobs)
    assert job['run_generation'] == 1
    assert job['created_by'] == 'alice'
    assert job['surface'] == jobs.surface
    assert 'execution_profile' not in job


def test_refresh_claims_exactly_one_new_run_under_concurrency(jobs):
    """并发刷新同一检索只开启一次新运行，代次只加一"""
    job = new_job(jobs)
    jobs.setter(job['search_id'], {'status': 'done', 'notes': 'old', 'results': [{'reason': 'old'}]})
    jobs.launch.reset_mock()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda unused: jobs.refresh(job['search_id']), range(24)))
    current = jobs.getter(job['search_id'])
    assert current['run_generation'] == 2
    assert current['notes'] == ''
    assert current['results'] == ([{'reason': 'old'}] if jobs.surface == 'paper' else [])
    jobs.launch.assert_called_once()


@pytest.mark.parametrize('terminal', ['deleted', 'cancelled', 'done', 'error'])
def test_terminal_state_fences_worker_writes(jobs, terminal):
    """检索已删除、取消、完成或失败后，运行中的 worker 不能再写入结果"""
    job = new_job(jobs)
    if terminal == 'deleted':
        jobs.delete(job['search_id'])
    else:
        jobs.setter(job['search_id'], {'status': terminal})
    with pytest.raises(SearchRunSuperseded):
        jobs.setter(job['search_id'], {'status': 'done', 'results': ['late']},
                    expected_generation=1, expected_status=('queued', 'running'))
    current = jobs.getter(job['search_id'])
    if terminal == 'deleted':
        assert current is None
    else:
        assert current['status'] == terminal
        assert current['results'] == []


def test_old_generation_and_missing_job_cannot_be_recreated(jobs):
    """旧代次的写入被拒绝，不存在的检索也不会因写入被重新创建"""
    job = new_job(jobs)
    jobs.setter(job['search_id'], {'status': 'done'})
    jobs.refresh(job['search_id'])
    for search_id in (job['search_id'], 'search_000000000000'):
        with pytest.raises(SearchRunSuperseded):
            jobs.setter(search_id, {'status': 'done'}, expected_generation=1, expected_status=('queued', 'running'))
    assert jobs.getter('search_000000000000') is None


def test_delayed_task_does_not_adopt_new_generation(jobs):
    """延迟启动的旧代任务不接管刷新后的新代运行"""
    job = new_job(jobs)
    jobs.setter(job['search_id'], {'status': 'done'})
    jobs.refresh(job['search_id'])
    jobs.worker(job['search_id'], 1)
    jobs.delegate.assert_not_called()
    assert jobs.getter(job['search_id'])['status'] == 'queued'


def test_launch_callback_is_bound_to_original_run(jobs, monkeypatch):
    """启动失败回调绑定原代次，刷新后迟到的失败不改写新运行状态"""
    job = new_job(jobs)
    from management_portal.resources.semantic_search_storage import KIND,table
    from management_portal.resources.semantic_search_store import database
    with database().read() as connection:
        before = connection.execute(f'SELECT * FROM {table()} WHERE kind=%s AND subject=%s',
                                    (KIND,job['search_id'])).fetchone()
    jobs.setter(job['search_id'], {'status':'done'})
    jobs.refresh(job['search_id'])
    from management_common.tasks.store import finish
    stale = {**dict(before),'lease_owner':'lost-scanner', 'attempts':1}
    with database().transaction() as connection:
        finish(connection,stale,delay=2,error="late launch failure")
    assert jobs.getter(job['search_id'])['status'] == 'queued'
    assert jobs.getter(job['search_id'])['error'] == ''


def test_catalog_surface_is_persisted_in_authoritative_job(monkeypatch):
    """检索记录保存发起检索的目录页面，不采用请求中的 resource_scope"""
    monkeypatch.setattr(semantic_search_jobs, 'start_task', lambda job: job)
    result = semantic_search_jobs.start_search('repo', {'query': 'fixture', 'resource_scope': 'knowledge'}, actor='alice')
    assert semantic_search_jobs.search_by_id('repo', result['search_id'])['surface'] == 'repo'


def test_society_claim_executes_frozen_input_and_fences_late_writes(tmp_path,monkeypatch):
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources.semantic_search_store import database
    from management_portal.resources.semantic_search_storage import KIND,task_id
    from management_portal.society_service.runtime.context_task_handlers import run_search
    from tests.support.shared_search_adapter_test_support import make_surface_jobs
    surface = make_surface_jobs('knowledge',tmp_path,monkeypatch)
    job = surface.create()
    search = job['search_id']
    with database().transaction() as connection:
        claim = tasks.claim_one(connection,'society-test',KIND,task_id(search,1),
                                owner_service='SocietyService',lease_seconds=60)
    with attempt_scope(claim):
        run_search(claim['task_id'],claim['payload'])
        with pytest.raises(SearchRunSuperseded):
            surface.setter(search,{'notes':'late attempt'})
    with database().read() as connection:
        row = tasks.read_task(connection,KIND,claim['task_id'])
    assert row['state'] == 'succeeded' and row['ended_at'] and row['lease_owner'] is None
    assert row['result_ref'] == {'search_id':search}
    assert row['payload']['input']['identity']['created_by'] == 'alice'
    assert surface.getter(search)['results'] and surface.getter(search)['notes'] != 'late attempt'


@pytest.mark.parametrize("change", ["refresh", "delete", "cancel", "lost-lease"])
def test_input_freeze_rechecks_authority_after_catalog_read(jobs, change):
    """读取候选期间发生换代、删除、取消或租约失效时不得冻结旧输入。"""
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources.semantic_search_store import database
    from management_portal.resources.semantic_search_storage import KIND, task_id

    job = new_job(jobs)
    search = job["search_id"]
    key = task_id(search, 1)
    with database().transaction() as connection:
        claim = tasks.claim_one(connection, "worker", KIND, key, owner_service="SocietyService", lease_seconds=60)
    assert claim

    def change_during_catalog_read():
        def change_state():
            if change == "refresh":
                jobs.setter(search, {"status": "done"})
                jobs.refresh(search)
            elif change == "delete":
                jobs.delete(search)
            else:
                with database().transaction() as connection:
                    if change == "cancel":
                        tasks.request_cancel(connection, KIND, key)
                    else:
                        assert tasks.finish(connection, claim, delay=1)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(change_state).result(timeout=5)
        return []

    with attempt_scope(claim), pytest.raises(SearchRunSuperseded):
        semantic_search_jobs.execution_input(job, change_during_catalog_read, lambda *_: ["prompt"])
    with database().read() as connection:
        assert "input" not in tasks.read_task(connection, KIND, key)["payload"]
        if change == "refresh":
            assert "input" not in tasks.read_task(connection, KIND, task_id(search, 2))["payload"]


def test_concurrent_input_builders_agree_on_one_snapshot(jobs):
    """并发准备同一代次时，两个执行者都采用先提交的同一份快照。"""
    import threading
    job = new_job(jobs)
    barrier = threading.Barrier(2, timeout=5)

    def build(title):
        def load_catalog():
            barrier.wait()
            return [{semantic_search_jobs.surface(jobs.surface).result_key: title}]

        return semantic_search_jobs.execution_input(job, load_catalog, lambda *_: [title])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(build, ["left", "right"])
    assert first == second
    assert first["prompts"] in (["left"], ["right"])


def test_run_writes_require_active_uncancelled_task_and_creator(jobs):
    """搜索领域拒绝其他创建者和取消请求之后的写入。"""
    from management_common.tasks import store as tasks
    from management_portal.resources.semantic_search_store import database
    from management_portal.resources.semantic_search_storage import KIND, task_id

    job = new_job(jobs)
    search = job["search_id"]
    wrong_actor = {**job, "created_by": "bob"}
    with pytest.raises(SearchRunSuperseded):
        semantic_search_jobs.SearchRun.from_job(wrong_actor).begin()
    with pytest.raises(SearchRunSuperseded):
        shared_search_adapter._input_snapshot(wrong_actor, [])
    with database().transaction() as connection:
        tasks.request_cancel(connection, KIND, task_id(search, 1))
    with pytest.raises(SearchRunSuperseded):
        semantic_search_jobs.SearchRun.from_job(job).begin()
    assert jobs.getter(search)["progress"] == 0


def test_pending_replay_preserves_position_and_checks_lease(jobs, monkeypatch):
    """同一观察重试不重复写回或通知，旧租约连相同进度也不能发布。"""
    from management_common.tasks import store as tasks
    from management_common.tasks.attempts import attempt_scope
    from management_portal.resources import semantic_search_store as storage
    from management_portal.resources.semantic_search_storage import KIND, task_id

    job = new_job(jobs)
    search = job["search_id"]
    run = semantic_search_jobs.SearchRun.from_job(job)
    with storage.database().transaction() as connection:
        claim = tasks.claim_one(connection, "observer", KIND, task_id(search, 1),
                                owner_service="SocietyService", lease_seconds=60)
    notify = Mock()
    monkeypatch.setattr(storage, "_notify", notify)
    publish = semantic_search_jobs.publish_projection_change
    with attempt_scope(claim):
        run.begin()
        run.batch_progress("second", 1, 3, waiting=True)
        before = jobs.getter(search)
        notify.reset_mock()
        publish.reset_mock()
        run.begin()
        run.batch_progress("first", 0, 3)
        run.batch_progress("second", 1, 3)
        run.batch_progress("second", 1, 3, waiting=True)
        assert jobs.getter(search) == before
        notify.assert_not_called()
        publish.assert_not_called()
        run.batch_progress("third", 2, 3)
        assert jobs.getter(search)["message_id"] == "third"
        assert not jobs.getter(search)["observation_pending"]
        notify.assert_called_once_with({search})
        publish.assert_called_once()
        with storage.database().transaction() as connection:
            assert tasks.finish(connection, claim, delay=1)
        with pytest.raises(SearchRunSuperseded):
            run.batch_progress("third", 2, 3)


def test_history_pressure_preserves_recoverable_search_and_frozen_input(jobs, monkeypatch):
    """历史超过上限时保留在途任务和输入，终态才允许连同输入一起回收。"""
    from management_common.tasks import store as tasks
    from management_portal.resources import semantic_search_store as storage
    from management_portal.resources.semantic_search_storage import KIND, task_id

    store = semantic_search_jobs.surface(jobs.surface).store
    monkeypatch.setattr(store, "limit", 1)
    first = new_job(jobs)
    sid = first["search_id"]
    snapshot = semantic_search_jobs.execution_input(first, lambda: [], lambda *_: ["original"])
    with store.locked():
        store.save({**first, "search_id": "search_ffffffffffff", "created_at": first["created_at"] + 1})
    assert jobs.getter(sid)["status"] == "queued"
    with store.locked():
        store.write(store.load())
    assert storage.stored_run_input(sid) == snapshot
    with storage.database().read() as connection:
        current = tasks.read_task(connection, KIND, task_id(sid, 1))
        assert current["state"] == "queued" and current["cancel_requested_at"] is None
    jobs.setter(sid, {"status": "done"})
    assert jobs.getter(sid) is None
    with storage.database().read() as connection:
        history = tasks.read_task(connection, KIND, task_id(sid, 1))
        assert history["state"] == "succeeded" and "input" not in history["payload"]
    assert jobs.getter("search_ffffffffffff")["status"] == "queued"


def test_catalog_personal_history_filters_before_limit_and_preserves_shared_links(monkeypatch):
    from management_portal.resources import catalog_search, semantic_search_store as storage

    monkeypatch.setattr(storage, "_notify", Mock())
    monkeypatch.setattr(catalog_search.permission_system, "allows", lambda *args: True)
    store = storage.KNOWLEDGE_SEARCHES
    records = [{"search_id": f"search_{n:012x}", "surface": "skill", "created_by": "alice",
                "created_at": 1700000000 + n, "query": f"query {n}"} for n in range(83)]
    records[81].update(created_by="bob", task_actor="carol")
    records[82].update(surface="experiment")
    with store.locked():
        store.write(records)

    def history(actor, **options):
        result = catalog_search.execute("ListCatalogSemanticSearches", {
            "resource_scope": "skill", "mine_only": True, **options,
        }, actor=actor)
        return [item["search_id"] for item in result["searches"]]

    shared = records[81]["search_id"]
    assert history("new") == []
    assert history("carol") == []
    assert history("bob") == [shared]
    assert history("new", include_search_id=shared) == [shared]
    assert history("new", include_search_id=records[82]["search_id"]) == []
    assert len(history("alice")) == 80
    assert history("alice", include_search_id=shared)[0] == shared
    assert len(history("new", mine_only=False)) == 80


def test_recent_page_filters_before_limiting_and_keeps_equal_second_order(monkeypatch):
    """任务列表先按页面或工程筛选，再按更新时间取前 80 条，同秒仍按原创建顺序。"""
    from management_portal.resources import semantic_search_store as storage
    from management_portal.resources.semantic_search_storage import table, KIND

    monkeypatch.setattr(storage, "_notify", Mock())
    store = storage.KNOWLEDGE_SEARCHES
    records = [{"search_id": f"search_{n:012x}", "surface": "repo" if n < 84 else "skill",
                "created_at": 1700000000 + n, "results": [{"resource_id": str(n)}]}
               for n in range(92)]
    with store.locked():
        store.write(reversed(records))
    with storage.database().transaction() as connection:
        connection.execute(f"""UPDATE {table()} SET updated_at='2026-12-01'::timestamptz +
                              CASE WHEN subject=%s THEN interval '1 second' ELSE interval '0' END
                              WHERE kind=%s""", (records[82]["search_id"], KIND))
    results = semantic_search_jobs.list_searches("repo")["searches"]
    assert [item["search_id"] for item in results] == [records[i]["search_id"] for i in (82, *range(79))]
    assert results[0]["results"] == records[82]["results"]
    board = storage.BOARD_SEARCHES
    with board.locked():
        board.write([{**job, "surface": "wall", "search_id": f"search_{n + 100:012x}",
                      "project": "one" if n < 3 else "two"} for n, job in enumerate(records)])
    assert [item["project"] for item in board.recent("wall", project="one", limit=80)] == ["one"] * 3
