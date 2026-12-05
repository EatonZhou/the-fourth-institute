"""
:module: resource.index-search
"""
from __future__ import annotations

import copy
import threading
from unittest.mock import Mock

import pytest

from management_portal.resources import semantic_search_jobs; from management_common.tasks import business_tasks; from management_portal.society_service.runtime import shared_search_adapter as adapter, shared_search_invocation as client
from tests.support.shared_search_adapter_test_support import SURFACES, surface_jobs
from tests.support.paper_search_batches_test_support import ACTOR, paper_jobs
from tests.support.shared_search_invocation_test_support import runtime


# The fixture stubs the starter; recovery tests restore the real one.
REAL_STARTER = semantic_search_jobs.start_task


def bound(jobs, arguments):
    job = arguments['job']
    parent = jobs.plans[tuple(job[field] for field in ('created_by', 'surface', 'search_id', 'run_generation'))]
    batch = next(item for item in parent['batches'] if item['batch_id'] == arguments['batch_id'])
    return parent, batch


def pending(jobs, arguments, *, unknown=False):
    parent, batch = bound(jobs, arguments)
    if batch['message_id'] not in jobs.submitted:
        jobs.submitted.append(batch['message_id'])
    batch['status'] = 'dispatching' if unknown else 'running'
    parent['status'] = 'running'
    arguments['on_assigned'](copy.deepcopy(batch))
    raise client.SharedSearchObservationPending(
        batch, input_state={} if unknown else {'message_id': batch['message_id'], 'status': 'running'},
    )


def worker(jobs, job, waiting=lambda: None):
    from management_portal.society_service.runtime.context_task_handlers import run_search
    while run_search(f"{job['search_id']}:{job['run_generation']}",job):
        waiting()


@pytest.mark.parametrize('unknown', [False, True])
def test_pending_retries_the_same_submission_on_every_surface(surface_jobs, monkeypatch, unknown):
    """各检索面遇到观察待定时由下一次任务认领继续观察原提交"""
    jobs = surface_jobs
    job = jobs.create()
    observations = []

    def invoke(**arguments):
        observations.append(arguments)
        if len(observations) <= 2:
            pending(jobs, arguments, unknown=unknown)
        bound(jobs, arguments)[1]['status'] = 'completed'  # original Execution finished, not a new dispatch
        return jobs.completion(**arguments)

    def waiting():
        current = jobs.getter(job['search_id'])
        assert current['status'] == 'running' and current['observation_pending']
        assert current['error'] == '' and current['results'] == []
        assert current['run_generation'] == job['run_generation']
        assert current['message_id'] == jobs.submitted[0]
        assert client.read_shared_search_plan(job=current, surface=jobs.surface)['batches'][0]['message_id'] == jobs.submitted[0]
        jobs.cancel.assert_not_called()

    jobs.invoke.side_effect = invoke
    wait = Mock(side_effect=waiting)
    worker(jobs, job, wait)

    assert wait.call_count == 2
    assert len(jobs.submitted) == 1
    for field in ('surface', 'prompt', 'batch_id', 'plan_fingerprint'):
        assert all(call[field] == observations[0][field] for call in observations)
    current = jobs.getter(job['search_id'])
    assert current['status'] == 'done' and not current['observation_pending']
    assert current['results'] and client.read_shared_search_plan(job=current, surface=jobs.surface)['status'] == 'completed'
    assert 'service_invocation' not in current
    assert jobs.prepare.call_count == 3
    jobs.cancel.assert_not_called()


def test_pending_second_batch_keeps_prior_success_and_never_publishes_partial_results(paper_jobs, monkeypatch):
    """第二批次观察待定时保留第一批次结果，且不发布部分结果"""
    jobs = paper_jobs
    job = jobs.create(ACTOR)
    attempts = []

    def invoke(**arguments):
        attempts.append(arguments['batch_id'])
        if arguments['batch_id'] == 'batch-1' and attempts.count('batch-1') == 1:
            pending(jobs, arguments)
        if arguments['batch_id'] == 'batch-1':
            bound(jobs, arguments)[1]['status'] = 'completed'
        return jobs.complete(**arguments)

    def waiting():
        current = jobs.getter(job['search_id'])
        assert current['completed_batch_count'] == 1
        assert current['results'] == [] and current['status'] == 'running'
        assert client.read_shared_search_plan(job=current, surface=jobs.surface)['batches'][0]['status'] == 'completed'
        jobs.cancel.assert_not_called()

    jobs.invoke.side_effect = invoke
    worker(jobs, job, waiting)
    assert attempts == ['batch-0','batch-1','batch-0','batch-1','batch-2']
    assert len(jobs.submitted) == len(set(jobs.submitted)) == 3
    assert len(jobs.getter(job['search_id'])['results']) == 6


@pytest.mark.parametrize('terminal', ['failed', 'cancelled', 'unreadable'])
def test_authoritative_terminal_after_pending_is_not_retried(paper_jobs, monkeypatch, terminal):
    """观察待定后批次进入失败、取消或不可读终态时不再重试"""
    jobs = paper_jobs
    job = jobs.create(ACTOR)
    count = 0

    def invoke(**arguments):
        nonlocal count
        count += 1
        if count == 1:
            pending(jobs, arguments)
        parent, batch = bound(jobs, arguments)
        batch['status'] = 'completed' if terminal == 'unreadable' else terminal
        batch['fenced'] = terminal == 'cancelled'
        parent.update(status=batch['status'], fenced=batch['fenced'])
        input_state = {} if terminal == 'unreadable' else {
            'state': terminal, 'message_id': batch['message_id'], 'error': {'message': 'provider read timed out'},
        }
        # Same message for all outcomes: adapter must use structure, not words.
        raise client.SharedSearchInvocationFailed('opaque failure', receipt=batch, input_state=input_state)

    jobs.invoke.side_effect = invoke
    with pytest.raises(client.SharedSearchInvocationFailed):
        worker(jobs, job, lambda: None)
    current = jobs.getter(job['search_id'])
    assert current['status'] == ('cancelled' if terminal == 'cancelled' else 'error')
    assert not current['observation_pending'] and current['results'] == []
    assert current['input_failure']['invocation_status'] == ('completed' if terminal == 'unreadable' else terminal)
    assert count == 2 and len(jobs.submitted) == 1
    jobs.cancel.assert_not_called()
    assert jobs.fail.call_count == (0 if terminal == 'cancelled' else 1)


def test_arbitrary_timeout_is_not_an_observation_pending_signal(paper_jobs, monkeypatch):
    """普通超时错误不视为观察待定，检索不等待直接记为失败"""
    jobs = paper_jobs
    job = jobs.create(ACTOR)
    jobs.invoke.side_effect = TimeoutError('provider read timed out')
    wait = Mock()
    with pytest.raises(TimeoutError):
        worker(jobs, job, wait)
    wait.assert_not_called()
    jobs.invoke.assert_called_once()
    jobs.cancel.assert_not_called()
    jobs.fail.assert_called_once()
    assert jobs.getter(job['search_id'])['status'] == 'error'


@pytest.mark.parametrize('field', ['search_id', 'message_id', 'batch_id', 'plan_fingerprint', 'input_fingerprint'])
def test_pending_from_another_binding_is_rejected(paper_jobs, monkeypatch, field):
    """绑定字段不匹配的观察待定回执被拒绝，检索记为失败"""
    jobs = paper_jobs
    job = jobs.create(ACTOR)

    def wrong(**arguments):
        receipt = copy.deepcopy(bound(jobs, arguments)[1])
        receipt[field] = 'wrong-binding'
        raise client.SharedSearchObservationPending(receipt)

    jobs.invoke.side_effect = wrong
    wait = Mock()
    with pytest.raises(ValueError):
        worker(jobs, job, wait)
    wait.assert_not_called()
    jobs.fail.assert_called_once()
    assert jobs.fail.call_args.kwargs['job']['search_id'] == job['search_id']
    jobs.cancel.assert_not_called()
    assert jobs.getter(job['search_id'])['results'] == []


@pytest.mark.parametrize('change', ['refresh', 'delete', 'cancel'])
def test_lifecycle_change_between_observations_never_revives_old_run(paper_jobs, monkeypatch, change):
    """两次观察之间检索被刷新、删除或取消后，旧运行不再恢复"""
    jobs = paper_jobs
    job = jobs.create(ACTOR)
    jobs.invoke.side_effect = lambda **arguments: pending(jobs, arguments)

    def change_lifecycle():
        patch = {'run_generation': 2, 'status': 'queued'} if change == 'refresh' else {
            'status': 'deleted' if change == 'delete' else 'cancelled', 'deleted': change == 'delete',
        }
        jobs.setter(job['search_id'], patch)

    worker(jobs, job, change_lifecycle)
    jobs.invoke.assert_called_once()
    current = jobs.getter(job['search_id'])
    assert current['status'] == {'refresh': 'queued', 'delete': 'deleted', 'cancel': 'cancelled'}[change]
    assert current['results'] == []


def poll(jobs, actor):
    return semantic_search_jobs.list_searches(jobs.surface, actor=actor, project='fixture')


def test_authenticated_reads_leave_recovery_to_society_scanner(surface_jobs, monkeypatch):
    jobs = surface_jobs
    job = jobs.create()
    jobs.setter(job['search_id'],{'observation_pending':True, 'step':'waiting for search service'})
    starter = Mock(side_effect=AssertionError('Read attempted to schedule a search'))
    monkeypatch.setattr(semantic_search_jobs,'start_task',starter)
    assert poll(jobs,job['created_by'])['searches'][0]['status'] == 'running'
    assert semantic_search_jobs.get_search(jobs.surface,job['search_id'],actor=job['created_by'])['status'] == 'running'
    starter.assert_not_called()
