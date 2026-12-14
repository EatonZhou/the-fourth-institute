"""Human consent belongs to one Fork initialization and its resulting Session."""
from __future__ import annotations

import hashlib

from . import backend as resident_backend, execution_work as resident_execution_work, record_domain as resident_record_domain, session_credits as resident_session_credits


def identity(job):
    return str((job.get('initialization_recovery') or {}).get('id') or job.get('execution_id') or '')


def authorize(resident_id, initialization_id, actor, consent, request_id):
    """Attach an authenticated decision to the unchanged initialization owner."""
    from .domain_common import now_iso
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        job = resident_execution_work.read(record)
        if (job.get('operation') != 'context_fork_create' or identity(job) != initialization_id
                or not resident_execution_work.is_active(job)):
            raise ValueError('初始化状态已变化，请重新读取并确认 credits')
        if resident_backend.execution_account(record).get('account_id') != consent['account_id']:
            raise ValueError('初始化目标账号已变化，请重新确认 credits')
        job['credits_authorization'] = {
            'account_id': consent['account_id'], 'operation_id': 'initialization-credits:' + request_id,
            'initialization_id': initialization_id, 'confirmed_by': actor, 'confirmed_at': now_iso(),
        }
        resident_execution_work.write(record, job)
        apply_preparation(record, job)


def _preparation_target(record, job):
    attempt = job.get('initialization_recovery') or {}
    if attempt:
        phase = 'create' if attempt.get('phase') in {'prepare', 'create'} else 'compact'
        return attempt['candidate_binding_id'], attempt['execution_ids'][phase]
    operation = job.get('initial_compaction_operation_id')
    execution_id = ('execution-' + hashlib.sha256(operation.encode()).hexdigest()[:24]
                    if operation else job['execution_id'])
    return resident_backend.execution_binding_id(record), execution_id


def synchronize(resident_id, execution_id):
    """Confirm the current credit scope immediately before creating a session."""
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        job = resident_execution_work.read(record)
        if job.get("execution_id") != execution_id:
            raise ValueError("初始化工作已变化")
        apply_preparation(record, job)


def apply_preparation(record, job):
    """Commit the step and its credit scope together under the caller's state lock."""
    authorization = job.get('credits_authorization') or {}
    if not authorization:
        return
    if (job.get('operation') != 'context_fork_create'
            or authorization['initialization_id'] != identity(job)):
        raise ValueError('credits 确认不属于当前初始化')
    binding, target_execution = _preparation_target(record, job)
    previous = (resident_record_domain.resident_quota_override(record)
                if binding == resident_backend.execution_binding_id(record)
                else record.get('credits_preparation_policy') or {})
    scope = {'account_id': authorization['account_id'], 'operation_id': authorization['operation_id'],
             'execution_id': target_execution}
    if previous.get('credits_scope') == scope and previous.get('enabled') and previous.get('binding_id') == binding:
        return
    policy = {
        'binding_id': binding, 'enabled': True, 'revision': int(previous.get('revision') or 0) + 1,
        'credits_scope': scope,
    }
    if binding == resident_backend.execution_binding_id(record):
        record['quota_reserve_override'] = policy
    else:
        record['credits_preparation_policy'] = policy
    resident_record_domain.save_resident_record(record, commit_configuration=True)


def promote(record, job):
    """Called under the initialization's completion lock before advancing inputs."""
    authorization = job.get('credits_authorization') or {}
    if not authorization:
        return
    if authorization['initialization_id'] != identity(job):
        raise ValueError('credits 确认不属于已完成的初始化')
    binding = resident_backend.session_record(record)
    resident_session_credits.promote(record, authorization, binding.get('provider_session_ref'))
    record.pop('credits_preparation_policy', None)
