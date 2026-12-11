"""Concurrent readers can independently read a changed dynamic catalog.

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


def test_reader_does_not_join_blocked_catalog_load(monkeypatch, generation):
    catalog = accounts.ExecutionAccounts((), provider_registry=object(), dynamic=True)
    started, release = threading.Event(), threading.Event()
    fresh = SimpleNamespace(account_id="fixture", aliases=())
    calls = []

    def load(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return SimpleNamespace(adapters={}, _accounts={"fixture": fresh})

    monkeypatch.setattr(accounts, "default_execution_accounts", load)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(catalog.accounts)
        try:
            assert started.wait(3)
            assert executor.submit(catalog.get, "fixture").result(3) is fresh
        finally:
            release.set()
        assert first.result() == (fresh,)
    assert catalog.accounts() == (fresh,)
    assert len(calls) == 2


def test_failed_refresh_does_not_advance_freshness(monkeypatch, generation):
    catalog = accounts.ExecutionAccounts((), provider_registry=object(), dynamic=True)
    previous = catalog._catalog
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
    assert catalog._catalog == previous
    assert catalog.accounts() == (fresh,)
    assert len(calls) == 2
