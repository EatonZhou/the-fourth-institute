"""Shared test fixtures for account observation store."""

from types import SimpleNamespace
from unittest.mock import Mock
from management_portal.execution.accounts.observation_store import AccountObservationStore
from management_portal.execution.accounts.monitor import AccountMonitor


def sample(remaining=80, reset=2000):
    return {'status': 'ok', 'checked_at': 1000,
            'rate_limits': [{'id': 'weekly', 'remaining_percent': remaining, 'resets_at': reset,
                             'window_duration_mins': 10080, 'observed_at': 900, 'stale': False}]}


def make_monitor(history=None):
    account = SimpleNamespace(account_id='one', provider='test', kind='service',
                              billing_account_id='', quota_policy='none', quota_enabled=False)
    accounts = Mock(adapters={'test': SimpleNamespace()})
    accounts.accounts.return_value = [account]
    accounts.observe.return_value = sample()
    accounts.runtime_catalog.return_value = {'models': []}
    history = history if history is not None else Mock()
    durable = AccountObservationStore()
    history.claim.side_effect = durable.claim
    history.state.side_effect = durable.state
    history.save_success.side_effect = durable.save_success
    history.release_unsent.side_effect = durable.release_unsent
    return AccountMonitor(accounts, Mock(), usage_store=Mock(), login_state_store=Mock(),
                          observation_store=history), account, accounts, history
