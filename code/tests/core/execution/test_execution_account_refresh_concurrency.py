"""Concurrent readers share the existing dynamic catalog refresh.

:module: execution.providers
"""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading

import pytest

from management_portal.execution.accounts import accounts


@pytest.fixture
def generation(monkeypatch):
    from management_common.state import notifications
    state = SimpleNamespace(number=1)
    state.snapshot = lambda *keys: state.number
    state.current = lambda token: token == state.number
    monkeypatch.setattr(notifications, "generations", lambda: state)
    return state


def test_changed_catalog_is_rebuilt_once_for_concurrent_readers(monkeypatch, record_property, generation):
    catalog = accounts.ExecutionAccounts((), provider_registry=object(), dynamic=True)
    ready, release, duplicate = threading.Event(), threading.Event(), threading.Event()
    start = threading.Barrier(9)
    calls = []
    fresh = SimpleNamespace(account_id='fixture', aliases=())

    def load(**kwargs):
        calls.append(kwargs)
        if len(calls) > 1:
            duplicate.set()
        ready.set()
        assert release.wait(3)
        return SimpleNamespace(adapters={}, _accounts={'fixture': fresh})

    def read(index):
        start.wait(3)
        return catalog.get('fixture') if index % 2 else catalog.accounts()[0]

    monkeypatch.setattr(accounts, 'default_execution_accounts', load)
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(read, index) for index in range(8)]
        try:
            start.wait(3)
            assert ready.wait(3)
            duplicate.wait(.1)
        finally:
            release.set()
        assert all(future.result(3) is fresh for future in futures)
    record_property('concurrent_readers', 8)
    record_property('catalog_rebuilds', len(calls))
    assert len(calls) == 1
    assert catalog.accounts() == (fresh,)
    assert len(calls) == 1
    generation.number += 1
    assert catalog.accounts() == (fresh,)
    assert len(calls) == 2


def test_failed_refresh_releases_lock_and_does_not_advance_freshness(monkeypatch, generation):
    catalog = accounts.ExecutionAccounts((), provider_registry=object(), dynamic=True)
    previous = catalog._catalog_token
    fresh = SimpleNamespace(account_id='fixture')
    calls = []

    def load(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise OSError('fixture source unavailable')
        return SimpleNamespace(adapters={}, _accounts={'fixture': fresh})

    monkeypatch.setattr(accounts, 'default_execution_accounts', load)
    with pytest.raises(OSError, match='fixture source unavailable'):
        catalog.accounts()
    assert catalog._catalog_token == previous
    assert catalog.accounts() == (fresh,)
    assert len(calls) == 2
