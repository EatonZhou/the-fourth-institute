"""Shared test fixtures for account close threshold."""

import pytest
from management_portal.execution.accounts.accounts import ExecutionAccount, ExecutionAccounts
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler


class Adapter:
    provider = 'claude'

    def accounts(self):
        return tuple(ExecutionAccount(name, self.provider, name, 'account:' + name,
            quota_policy='reserve' if name.startswith('pct') else 'none',
            billing_account_id='' if name.startswith('pct') else 'billing_' + name)
            for name in ['pct_a', 'pct_b', 'cny', 'usd'])

    def resolve(self, route_id, options, **kwargs):
        return next(a for a in self.accounts() if a.route_id == route_id)

    def observe(self, account, **kwargs):
        return {'status': 'ok', 'rate_limits': []}


@pytest.fixture
def scheduler():
    result = Scheduler(accounts=ExecutionAccounts((Adapter(),)), quota_reserve_enabled=True,
                       dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    with result.changes.connect() as connection:
        for account in result.accounts.accounts():
            for prefix in ('quota', 'quota_threshold'):
                connection.execute('DELETE FROM execution_store_meta WHERE key=%s', (f'{prefix}:{account.capacity_key}',))
        connection.commit()
    result.register_worker(worker_id='close-test', build_id='test', capabilities=['agent_session:claude'])
    return result


def state(scheduler, account):
    return scheduler.health()['capacity_partitions']['account:' + account]['quota_reserve']


def submit(scheduler, account):
    request = ExecutionRequest.new(actor='test', prompt='Close threshold', service_type='agent_session',
        provider='claude', operation='turn', session=SessionOptions(mode='stateless', backend_route_id=account))
    scheduler.submit(request)
    return request


def claim(scheduler):
    return scheduler.claim(worker_id='close-test', capabilities=['agent_session:claude'])
