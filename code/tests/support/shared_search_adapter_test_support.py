"""Shared test fixtures for shared search adapter."""

from __future__ import annotations
import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from management_portal.features.wall import search_catalog as board_semantic_search_backend; from management_portal.features.paper import search as paper_search; from management_portal.society_service.resident import handoff as resident_handoff; from management_portal.resources import semantic_search_jobs; from management_portal.society_service.runtime import shared_search_adapter as adapter, shared_search_invocation
from knowledge_board_lan import knowledge_backend


SURFACES = ['knowledge', 'skill', 'repo', 'article', 'experiment', 'paper', 'wall']


@pytest.fixture(params=SURFACES)
def surface_jobs(request, tmp_path, monkeypatch):
    return make_surface_jobs(request.param, tmp_path, monkeypatch)


def make_surface_jobs(surface, tmp_path, monkeypatch):
    getter = lambda search_id: semantic_search_jobs.search_by_id(surface, search_id)
    setter = lambda search_id, patch, **kwargs: semantic_search_jobs.set_search(surface, search_id, patch, **kwargs)
    monkeypatch.setattr(semantic_search_jobs, 'publish_local_projection_change', Mock())
    monkeypatch.setattr(semantic_search_jobs, 'start_task', lambda job: job)
    # The WALL project check reads WALL itself; the fixture project stands for an open one.
    monkeypatch.setattr(semantic_search_jobs, '_project',
                        lambda declared, project, actor: str(project or '') if declared.project else '')
    board = surface == 'wall'
    start = lambda actor: semantic_search_jobs.start_search(
        surface, {'query': actor + ' query', **({'project': 'fixture'} if board else {})}, actor=actor)
    key = adapter.result_key(surface)
    identifier = ('decision' if surface == 'knowledge' else surface) + '_0123456789ab'
    candidates = {
        'alice': [{key: identifier, 'resource_type': surface,
                   'title': 'alice candidate', 'preview': 'alice private preview', 'summary': 'alice private summary',
                   'path': '/forbidden/file', 'allowed_paths': ['/forbidden'], 'private_history': 'never send history',
                   'attributes': {'owner_ids': ['alice'], 'secret': 'never send raw attrs'}, 'source': {'path': '/forbidden'}}],
        'bob': [{key: identifier, 'resource_type': surface,
                 'title': 'bob candidate', 'summary': 'bob private summary'}],
    }
    reads = []
    def records(actor):
        reads.append(actor)
        return candidates[actor]
    if board:
        monkeypatch.setattr(board_semantic_search_backend, 'search_catalog', lambda job: records(job['created_by']))
    elif surface == 'paper':
        monkeypatch.setattr(paper_search, 'resource_index_papers', lambda *, actor: records(actor))
    elif surface == 'knowledge':
        monkeypatch.setattr(knowledge_backend, 'resource_index_snapshot', lambda *, actor, active_only: {'items': records(actor)})
    else:
        service = Mock()
        service.query.side_effect = lambda *, actor, **kwargs: {'resources': records(actor)}
        monkeypatch.setattr('management_portal.resources.get_resource_service', lambda: service)
    def create(actor='alice'):
        result = start(actor)
        return setter(result['search_id'], {'execution_contract': adapter.CONTRACT})
    plans = {}
    submitted = []
    def identity(job):
        return tuple(job[field] for field in ('created_by', 'surface', 'search_id', 'run_generation'))
    def prepare(*, job, surface, prompts):
        plan_key = identity(job)
        fingerprint = hashlib.sha256(json.dumps([plan_key, prompts]).encode()).hexdigest()
        if plan_key in plans:
            assert plans[plan_key]['plan_fingerprint'] == fingerprint
            return copy.deepcopy(plans[plan_key])
        receipt = {field: job[field] for field in ('search_id', 'surface', 'created_by', 'run_generation')}
        receipt.update({'resident_id': 'resident_0123456789ab', 'lineage_id': 'lineage_0123456789ab',
                        'binding': {'revision': 7}, 'plan_fingerprint': fingerprint, 'status': 'prepared',
                        'fenced': False, 'is_current_generation': True})
        batches = [{**receipt, 'batch_id': f'batch-{index}',
                    'input_fingerprint': hashlib.sha256(prompt.encode()).hexdigest(),
                    'message_id': f'execution_{fingerprint[:12]}_{index}',
                    'resident_id': f'agent_{fingerprint[:12]}_{index}'} for index, prompt in enumerate(prompts)]
        receipt.update({'batches': batches, 'batch_count': len(batches)})
        if len(batches) == 1:
            receipt.update({field: batches[0][field] for field in ('message_id', 'resident_id')})
        plans[plan_key] = receipt
        return copy.deepcopy(receipt)
    def observe(*, job, surface):
        if identity(job) not in plans:
            raise KeyError('no receipt')
        return {'receipt': copy.deepcopy(plans[identity(job)]), 'execution': {}}
    def completion(**kwargs):
        job = kwargs['job']
        parent = plans[identity(job)]
        receipt = next(batch for batch in parent['batches'] if batch['batch_id'] == kwargs['batch_id'])
        assert kwargs['plan_fingerprint'] == receipt['plan_fingerprint']
        assert hashlib.sha256(kwargs['prompt'].encode()).hexdigest() == receipt['input_fingerprint']
        kwargs['on_assigned'](copy.deepcopy(receipt))
        assert not kwargs['cancellation_requested']()
        if receipt['status'] != 'completed':
            submitted.append(receipt['message_id'])
        receipt['status'] = 'completed'
        parent['status'] = 'completed' if all(batch['status'] == 'completed' for batch in parent['batches']) else 'running'
        return {'message': json.dumps({'results': [{key: identifier, 'reason': 'authorized reason', 'score': 91},
                                                   {key: 'never-authorized', 'reason': 'discard', 'score': 100}], 'notes': 'fixture notes'}),
                'receipt': copy.deepcopy(receipt), 'run_generation': job['run_generation'],
                'batch_id': receipt['batch_id'], 'plan_fingerprint': receipt['plan_fingerprint'],
                'message_id': receipt['message_id']}
    invoke = Mock(side_effect=completion)
    prepare_mock = Mock(side_effect=prepare)
    observe_mock = Mock(side_effect=observe)
    monkeypatch.setattr(shared_search_invocation, 'prepare_shared_search_batches', prepare_mock)
    monkeypatch.setattr(shared_search_invocation, 'run_shared_search_batch', invoke)
    monkeypatch.setattr(resident_handoff, 'run_shared_search_turn', Mock(side_effect=AssertionError('adapter must prepare the complete plan')))
    monkeypatch.setattr(resident_handoff, 'run_resident_turn', Mock(side_effect=AssertionError('legacy invocation is forbidden')))
    monkeypatch.setattr(shared_search_invocation, 'get_shared_search_invocation', observe_mock)
    monkeypatch.setattr(shared_search_invocation, 'read_shared_search_plan',
                        lambda *, job, surface: copy.deepcopy(plans.get(identity(job))))
    def cancel_parent(*, job, surface, deleted=False):
        parent = plans.get(identity(job))
        if parent:
            parent.update({'fenced': True, 'status': 'cancelled'})
        return parent
    cancel = Mock(side_effect=cancel_parent)
    monkeypatch.setattr(shared_search_invocation, 'cancel_shared_search_invocation', cancel)
    def fail_parent(*, job, surface, plan_fingerprint=''):
        parent = plans.get(identity(job))
        if parent:
            assert not plan_fingerprint or parent['plan_fingerprint'] == plan_fingerprint
            parent.update({'fenced': True, 'status': 'failed', 'fence_reason': 'failed'})
        return parent
    fail = Mock(side_effect=fail_parent)
    monkeypatch.setattr(shared_search_invocation, 'fail_shared_search_invocation', fail)
    return SimpleNamespace(surface=surface, getter=getter, setter=setter, create=create,
                           invoke=invoke, completion=completion, cancel=cancel, fail=fail, reads=reads, candidates=candidates,
                           key=key, identifier=identifier, tmp=tmp_path, plans=plans, submitted=submitted,
                           prepare=prepare_mock, observe=observe_mock)
