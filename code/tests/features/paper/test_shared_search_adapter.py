"""
:module: resource.index-search
"""
from __future__ import annotations

from tests.support.shared_search_adapter_test_support import make_surface_jobs, surface_jobs
import json
from types import SimpleNamespace

import pytest

from management_portal.features.paper import search as paper_search; from management_portal.resources import semantic_search_jobs, semantic_search_store; from management_portal.society_service.runtime import shared_search_adapter as adapter, shared_search_invocation
from management_portal.resources.semantic_search_runs import SearchRunSuperseded


@pytest.fixture(autouse=True)
def isolate_catalog_contributions():
    # Each case supplies a new candidate catalog, including the Wall callback.
    from management_portal.features.registry import contributions
    contributions.cache_clear()
    try:
        yield
    finally:
        contributions.cache_clear()


def test_every_surface_uses_authoritative_actor_inline_candidates_and_receipt(surface_jobs):
    """各检索页面按创建者读取候选并保存冻结输入与回执"""
    jobs = surface_jobs
    first = jobs.create()
    adapter.run_search_job(first['search_id'], jobs.surface, 1)
    assert jobs.reads == ['alice', 'alice', 'alice']
    call = jobs.invoke.call_args.kwargs
    assert call['job']['created_by'] == 'alice'
    assert call['surface'] == jobs.surface
    assert call['job']['run_generation'] == 1
    assert 'alice private' in call['prompt']
    for forbidden in ['/forbidden', 'never send', 'bob private', 'allowed_paths', 'owner_ids']:
        assert forbidden not in call['prompt']
    current = jobs.getter(first['search_id'])
    assert current['status'] == 'done'
    assert len(current['results']) == 1
    receipt = jobs.plan(current)
    assert 'service_invocation' not in current
    assert receipt['created_by'] == 'alice'
    assert current['message_id'] == receipt['message_id']
    frozen = semantic_search_store.stored_run_input(first['search_id'])
    assert frozen['identity'] == {'search_id': first['search_id'], 'created_by': 'alice',
                                  'surface': jobs.surface, 'run_generation': 1}


def test_same_page_two_actors_never_share_candidate_prompt_or_run_identity(surface_jobs):
    """同页不同用户的检索候选提示词与运行身份隔离"""
    jobs = surface_jobs
    alice = jobs.create('alice')
    bob = jobs.create('bob')
    adapter.run_search_job(alice['search_id'], jobs.surface, 1)
    adapter.run_search_job(bob['search_id'], jobs.surface, 1)
    first, second = [call.kwargs for call in jobs.invoke.call_args_list]
    assert first['job']['created_by'] == 'alice' and second['job']['created_by'] == 'bob'
    assert first['job']['search_id'] != second['job']['search_id']
    assert 'bob private' not in first['prompt'] and 'alice private' not in second['prompt']


def test_result_write_rechecks_current_resource_access(surface_jobs):
    """检索结果写回前重新检查当前资源访问权限"""
    jobs = surface_jobs
    job = jobs.create()
    def revoke(**kwargs):
        result = jobs.completion(**kwargs)
        jobs.candidates['alice'] = []
        return result
    jobs.invoke.side_effect = revoke
    adapter.run_search_job(job['search_id'], jobs.surface, 1)
    assert jobs.getter(job['search_id'])['results'] == []


def test_deleted_during_invocation_fences_result_and_uses_original_generation(surface_jobs):
    """调用期间删除检索阻止结果写回并取消原代次"""
    jobs = surface_jobs
    job = jobs.create()
    def remove(**kwargs):
        result = jobs.completion(**kwargs)
        _delete(jobs, job['search_id'])
        assert kwargs['cancellation_requested']()
        return result
    jobs.invoke.side_effect = remove
    adapter.run_search_job(job['search_id'], jobs.surface, 1)
    assert jobs.getter(job['search_id']) is None
    assert semantic_search_store.stored_run_input(job['search_id']) is None
    assert jobs.cancel.call_args.kwargs['job']['run_generation'] == 1
    assert jobs.cancel.call_args.kwargs['deleted'] is True


def test_invalid_generation_or_missing_contract_never_invokes(surface_jobs):
    """检索代次无效或缺少执行契约时不发起调用"""
    jobs = surface_jobs
    job = jobs.create()
    with pytest.raises(SearchRunSuperseded):
        adapter.run_search_job(job['search_id'], jobs.surface, 2)
    jobs.setter(job['search_id'], {'execution_contract': ''})
    with pytest.raises(ValueError, match='contract'):
        adapter.run_search_job(job['search_id'], jobs.surface, 1)
    jobs.invoke.assert_not_called()


def test_large_knowledge_catalog_is_submitted_without_omitting_candidates():
    """大型知识候选目录完整写入检索提示词"""
    job = {'surface': 'knowledge', 'query': 'test'}
    catalog = [{'kb_id': f'decision_{index:012x}', 'summary': 'data' * 1000} for index in range(150)]
    prompt = adapter.candidate_prompt(job, catalog)
    assert json.loads(prompt.split('\n', 1)[1])['candidates'] == catalog


@pytest.mark.parametrize('surface_jobs', ['paper'], indirect=True)
def test_paper_refresh_keeps_authorized_previous_results_and_skips_recomparison(surface_jobs):
    """论文刷新保留仍获授权的旧结果且跳过重复比较"""
    jobs = surface_jobs
    job = jobs.create()
    jobs.setter(job['search_id'], {
        'refresh_skip_paper_ids': [jobs.identifier],
        'results': [{'paper_id': jobs.identifier, 'score': 83, 'reason': 'prior authorized match'}],
    })
    adapter.run_search_job(job['search_id'], 'paper', 1)
    assert jobs.identifier not in jobs.invoke.call_args.kwargs['prompt']
    results = jobs.getter(job['search_id'])['results']
    assert len(results) == 1 and results[0]['reason'] == 'prior authorized match'


def test_same_generation_reuses_frozen_input_when_catalog_gains_items(surface_jobs):
    """同代次重跑在目录新增候选后仍复用冻结输入"""
    jobs = surface_jobs
    job = jobs.create()
    frozen = adapter._input_snapshot(job,adapter.authorized_catalog(job))
    added_id = jobs.identifier.replace('0123456789ab','1123456789ab')
    jobs.candidates['alice'].append({jobs.key:added_id,'title':'new visible candidate'})
    assert adapter._input_snapshot(job,adapter.authorized_catalog(job)) == frozen
    jobs.reads.clear()
    adapter.run_search_job(job['search_id'],jobs.surface,1)
    # Recheck authorization before dispatch and publication, not to replan the frozen input.
    assert jobs.reads == ['alice', 'alice']
    assert added_id not in jobs.invoke.call_args.kwargs['prompt']


def test_stale_delete_and_cancel_failure_do_not_erase_live_inputs(tmp_path, monkeypatch):
    """旧代取消回执丢失或删除提示迟到都不会移除历史和当前输入。"""
    from tests.support.shared_search_adapter_test_support import make_surface_jobs
    from management_common.tasks import store as tasks
    from management_portal.resources.semantic_search_storage import KIND, task_id

    jobs = make_surface_jobs("paper", tmp_path, monkeypatch)
    original = jobs.create()
    search = original["search_id"]
    adapter.run_search_job(search, "paper", 1)
    first = semantic_search_store.stored_run_input(search, 1)
    semantic_search_jobs.refresh_search("paper", {"search_id": search}, "alice")
    second = adapter._input_snapshot(jobs.getter(search))
    jobs.cancel.side_effect = ConnectionError("cancel acknowledgement lost")
    with pytest.raises(ConnectionError):
        adapter.cancel_run(original, deleted=True)
    assert jobs.cancel.call_args.kwargs["deleted"] is False
    assert semantic_search_store.stored_run_input(search, 1) == first
    assert semantic_search_store.stored_run_input(search, 2) == second
    jobs.cancel.side_effect = None
    adapter.cancel_run(original, deleted=True)
    assert jobs.cancel.call_args.kwargs["deleted"] is False
    assert semantic_search_store.stored_run_input(search, 2) == second
    assert jobs.getter(search)["status"] == "queued"

    _delete(jobs, search)
    with semantic_search_store.database().read() as connection:
        for generation in (1, 2):
            row = tasks.read_task(connection, KIND, task_id(search, generation))
            assert "input" not in row["payload"]
            if generation == 1:
                assert row["state"] == "succeeded"
            else:
                assert row["cancel_requested_at"] is not None


def test_page_worker_routes_new_runs_through_system_contract(surface_jobs):
    """页面工作线程通过系统契约执行新检索"""
    jobs = surface_jobs
    job = jobs.create()
    adapter.run_search_job(job['search_id'],jobs.surface,1)
    jobs.invoke.assert_called_once()
    assert jobs.getter(job['search_id'])['execution_contract'] == adapter.CONTRACT
    assert jobs.getter(job['search_id'])['status'] == 'done'


def test_missing_duty_holder_errors_without_legacy_fallback(surface_jobs):
    """未登记检索职责承担者时记录错误且不回退旧调用"""
    from management_portal.tools.application_targets import ApplicationUnconfigured
    jobs = surface_jobs
    job = jobs.create()
    jobs.invoke.side_effect = ApplicationUnconfigured('Portal 职责 search.knowledge 尚未登记承担者 (not configured)')
    with pytest.raises(ApplicationUnconfigured):
        adapter.run_search_job(job['search_id'],jobs.surface,1)
    current = jobs.getter(job['search_id'])
    assert current['status'] == 'error'
    assert 'not configured' in current['error']
    assert current['created_by'] == 'alice'


def test_failure_finalization_is_distinct_from_explicit_cancellation(surface_jobs, subtests):
    """共享检索失败收尾与显式取消隔离

    验证各检索页面使用失败收尾保留真实错误，区分失败、取消、删除、换代与未知fence，并安全处理prepare之前和响应丢失的失败。

    :importance: P1
    :aspects: functional, behavior
    """
    jobs = surface_jobs
    scenarios = [
        ('provider_failure', 'failed', False, '', True, 'error', True),
        ('failed_fence', 'failed', True, 'failed', True, 'error', False),
        ('unknown_fence', 'prepared', True, 'unknown', True, 'error', False),
        ('cancelled', 'cancelled', True, 'cancelled', True, 'cancelled', False),
        ('deleted', 'prepared', True, 'deleted', True, 'cancelled', False),
        ('superseded', 'prepared', True, 'superseded', True, 'cancelled', False),
        ('foreign_receipt', 'cancelled', True, 'cancelled', False, 'error', True),
    ]
    for scenario, invocation_status, fenced, reason, trusted, expected_status, should_fail in scenarios:
        with subtests.test(scenario=scenario):
            job = jobs.create()
            jobs.cancel.reset_mock()
            jobs.fail.reset_mock()
            def reject(**arguments):
                receipt = {field: job[field] for field in ('created_by', 'surface', 'search_id', 'run_generation')}
                receipt.update(status=invocation_status, fenced=fenced, fence_reason=reason, is_current_generation=True)
                if not trusted:
                    receipt['created_by'] = 'bob'
                raise shared_search_invocation.SharedSearchInvocationFailed('opaque failure', receipt=receipt)
            jobs.invoke.side_effect = reject
            with pytest.raises(shared_search_invocation.SharedSearchInvocationFailed, match='opaque failure'):
                adapter.run_search_job(job['search_id'], jobs.surface, 1)
            current = jobs.getter(job['search_id'])
            assert current['status'] == expected_status
            assert current['results'] == []
            jobs.cancel.assert_not_called()
            assert jobs.fail.call_count == int(should_fail)
            if should_fail:
                assert jobs.fail.call_args.kwargs['job']['search_id'] == job['search_id']
                assert jobs.fail.call_args.kwargs['plan_fingerprint']
            if trusted:
                assert current['input_failure']['fence_reason'] == reason
    prepare = jobs.prepare.side_effect
    for create_plan in (False, True):
        with subtests.test(prepare_response_lost=create_plan):
            job = jobs.create()
            jobs.cancel.reset_mock()
            jobs.fail.reset_mock()
            jobs.invoke.reset_mock()
            def unavailable(**arguments):
                if create_plan:
                    prepare(**arguments)
                raise ConnectionError('prepare response unavailable')
            jobs.prepare.side_effect = unavailable
            with pytest.raises(ConnectionError, match='prepare response unavailable'):
                adapter.run_search_job(job['search_id'], jobs.surface, 1)
            assert jobs.getter(job['search_id'])['status'] == 'error'
            jobs.invoke.assert_not_called()
            jobs.cancel.assert_not_called()
            jobs.fail.assert_called_once()
            assert jobs.fail.call_args.kwargs['plan_fingerprint'] == ''
    jobs.prepare.side_effect = prepare


def test_delete_before_assignment_fences_search_generation(surface_jobs):
    """检索分配执行前删除也会封锁当前代次"""
    jobs = surface_jobs
    job = jobs.create()
    _delete(jobs, job['search_id'])
    assert jobs.getter(job['search_id']) is None
    with pytest.raises((SearchRunSuperseded, ValueError)):
        adapter.authoritative_job(job['search_id'], jobs.surface, 1)
    _claim_deleted_search(job)


def _claim_deleted_search(job):
    from management_common.state import deletions
    from management_common.tasks import store
    cause = 'delete-search:' + job['search_id']
    with store.database().transaction() as connection:
        attempt = store.claim_one(connection, 'test-worker', deletions.cleanup_kind('SocietyService'),
                                  cause, owner_service='SocietyService', lease_seconds=60)
    assert attempt['payload']['objects'] == [{
        'kind': 'search', 'resource_id': job['search_id'], 'created_by': job['created_by'],
        'surface': job['surface'], 'run_generation': job['run_generation'],
    }]
    assert attempt['payload']['routes']['service-invocations:search'] == 'SocietyService'
    assert 'service-invocations:search' in attempt['payload']['steps']
    return attempt


def _delete(jobs, search_id):
    semantic_search_jobs.delete_search(jobs.surface, {'search_id': search_id, 'project': 'fixture'}, actor='alice')


def test_deleting_a_search_removes_its_frozen_input(surface_jobs):
    """删除检索同时删除冻结输入

    各检索页面删除 Saved Search 后，其 semantic_search_input 冻结输入随之删除，其他检索的输入保留；已删除检索再运行也不会重新冻结输入。

    :aspects: functional, behavior
    """
    jobs = surface_jobs
    job = jobs.create()
    kept = jobs.create('bob')
    adapter.run_search_job(job['search_id'], jobs.surface, 1)
    adapter.run_search_job(kept['search_id'], jobs.surface, 1)
    assert semantic_search_store.stored_run_input(job['search_id']) is not None
    _delete(jobs, job['search_id'])
    assert semantic_search_store.stored_run_input(job['search_id']) is None
    assert semantic_search_store.stored_run_input(kept['search_id']) is not None
    # A run of the deleted search cannot freeze its input again.
    try:
        adapter.run_search_job(job['search_id'], jobs.surface, 1)
    except (SearchRunSuperseded, KeyError, ValueError):
        pass
    assert semantic_search_store.stored_run_input(job['search_id']) is None


def test_failed_cancellation_still_removes_frozen_input(surface_jobs, monkeypatch):
    """取消失败时仍删除冻结输入

    删除检索时取消执行失败，检索仍标记为已删除，冻结输入仍被删除。

    :aspects: functional, behavior
    """
    jobs = surface_jobs
    job = jobs.create()
    adapter.run_search_job(job['search_id'], jobs.surface, 1)
    from management_common.state import cleanup_rpc, deletions
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    _delete(jobs, job['search_id'])
    attempt = _claim_deleted_search(job)
    from tests.support.project_deletion_test_support import isolated_cleanup_worker
    isolated_cleanup_worker(monkeypatch)
    original = cleanup_rpc.dispatch
    def unavailable(worker, step, service):
        if step == 'service-invocations:search' and service == 'SocietyService':
            raise RuntimeError('SocietyService unavailable')
        return original(worker, step, service)
    monkeypatch.setattr(cleanup_rpc, 'dispatch', unavailable)
    with attempt_scope(attempt), pytest.raises(RuntimeError, match='SocietyService unavailable'):
        cleanup_rpc.run_cleanup(attempt['task_id'], attempt['payload'])
    with store.database().transaction() as connection:
        assert store.finish(connection, attempt, delay=1, error='SocietyService unavailable')
    assert jobs.getter(job['search_id']) is None
    assert semantic_search_store.stored_run_input(job['search_id']) is None


def test_searches_trimmed_from_their_list_lose_their_frozen_input():
    """超出列表上限的检索删除冻结输入

    检索列表超过上限被截断时（知识、看板与论文检索），被移出列表的检索的冻结输入一并删除，留在列表中的保留。

    :aspects: functional, behavior
    """
    def freeze(search_id):
        identity = {"search_id": search_id, "created_by": "", "surface": "trim_probe_semantic_search", "run_generation": 0}
        semantic_search_store.run_input(search_id, identity, lambda: {"identity": identity})
    ids = [f'search_{index:012x}' for index in range(5)]
    searches = semantic_search_store.SearchStore('trim_probe_semantic_search',limit=3)
    with searches.locked():
        searches.write([{'search_id':sid} for sid in ids[-3:]])
    for sid in ids[-3:]:
        freeze(sid)
    for sid in ids[:2]:
        with pytest.raises(SearchRunSuperseded):
            freeze(sid)
    assert [job['search_id'] for job in searches.load()] == ids[2:]
    assert [semantic_search_store.stored_run_input(search_id) is not None for search_id in ids] == [False, False, True, True, True]

def test_paper_search_freezes_owner_project_scope_before_batching(tmp_path, monkeypatch, subtests):
    """Paper 语义搜索在分批前冻结工程范围

    授权候选复用 Paper 工程筛选规则，旧全库记录保持兼容，观察不改写范围或重新派发。

    :module: workflow.paper
    :importance: P1
    :aspects: functional, behavior
    """
    jobs = make_surface_jobs('paper', tmp_path, monkeypatch)
    flags = {'has_pdf': False, 'has_analysis': False, 'has_summary': False}
    jobs.candidates['alice'] = [
        {**flags, 'paper_id': jobs.identifier, 'title': 'Linked paper', 'project_ids': ['ACLink']},
        {**flags, 'paper_id': 'paper_1123456789ab', 'title': 'Other paper', 'project_ids': ['RobotWorker']},
        {**flags, 'paper_id': 'paper_2123456789ab', 'title': 'Relation paper', 'relations': {'projects': [{'project_id': 'ACLink'}]}},
        {**flags, 'paper_id': 'paper_3123456789ab', 'title': 'Unassigned paper'},
    ]
    scenarios = [
        ('', [jobs.identifier, 'paper_1123456789ab', 'paper_2123456789ab', 'paper_3123456789ab']),
        ('ACLink', [jobs.identifier, 'paper_2123456789ab']),
        ('project:aclink', [jobs.identifier, 'paper_2123456789ab']),
        ('Unknown', []),
    ]
    for project, expected in scenarios:
        with subtests.test(project=project):
            public = semantic_search_jobs.start_search('paper', {'query': 'neural networks', 'project': project}, actor='alice')
            current = jobs.getter(public['search_id'])
            assert public['project'] == current['project'] == project
            assert [row['paper_id'] for row in adapter.authorized_catalog(current)] == expected
            adapter.run_search_job(public['search_id'], 'paper', 1)
            assert jobs.getter(public['search_id'])['status'] == 'done'
            prompt = jobs.prepare.call_args.kwargs['prompts'][0]
            payload = json.loads(prompt.split('\n', 1)[1])
            assert [row['paper_id'] for row in payload['candidates']] == expected
            assert all(actor == 'alice' for actor in jobs.reads)
            submitted = list(jobs.submitted)
            semantic_search_jobs.get_search('paper', public['search_id'], actor='alice')
            assert jobs.submitted == submitted
            assert jobs.getter(public['search_id'])['project'] == project


def test_paper_candidates_from_the_index_carry_paper_id_and_projects(monkeypatch):
    """Paper 候选取自资源索引记录（ID 字段为 id），语义搜索以 paper_id 命名候选并带上 Project 列表

    :design: decision_eb066fbea4ed
    """
    record = {'resource_id': 'paper_0123456789ab', 'resource_type': 'paper', 'title': 'T', 'summary': 'A',
              'attributes': {'year': '2026', 'has_pdf': True, 'has_analysis': False, 'has_summary': False,
                             'project_ids': ['ACLink']}}
    monkeypatch.setattr(paper_search, 'get_resource_service',
                        lambda: SimpleNamespace(query=lambda **kwargs: {'resources': [record], 'total': 1}))
    assert adapter.minimal_catalog('paper', paper_search.semantic_search_catalog(actor='alice')) == [
        {'paper_id': 'paper_0123456789ab', 'title': 'T', 'abstract': 'A', 'year': '2026', 'projects': ['ACLink']}]


def test_resource_candidates_are_not_cut_at_one_query_page(monkeypatch):
    """资源页面的候选是全部可读记录，搜索层不设数量上限

    :design: decision_eb066fbea4ed
    """
    rows = [{'resource_id': f'repo_{number:012x}', 'resource_type': 'repo', 'title': f'R{number}', 'attributes': {}}
            for number in range(5003)]
    monkeypatch.setattr('management_portal.resources.get_resource_service', lambda: SimpleNamespace(
        query=lambda **kwargs: {'resources': rows[kwargs['offset']:kwargs['offset'] + kwargs['limit']], 'total': len(rows)}))
    catalog = adapter.authorized_catalog({'surface': 'repo', 'created_by': 'alice'})
    assert len(catalog) == 5003
