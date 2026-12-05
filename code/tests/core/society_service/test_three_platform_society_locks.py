"""Lock-only checks: no live Lineage, publication, or Harness operation.

:module: platform.core
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from management_common.file.lock import try_lock_descriptor, unlock_descriptor
from management_portal.society_service import invariant_locks as locks
def free(scope):
    with locks.external_lock(scope, blocking=False) as owned:
        return owned


def test_transaction_lock_and_callbacks_follow_outer_commit():
    events = []
    with locks._invariant_scope("test-reentrant", transactional=True):
        with locks._invariant_scope("test-reentrant"):
            assert not free("test-reentrant")
            locks.defer_until_state_unlock(lambda: events.append(free("test-reentrant")))
        assert not free("test-reentrant") and not events
    assert events == [True] and not locks.lock_held()


def test_nonblocking_ownership_is_released_on_failure():
    with pytest.raises(RuntimeError):
        with locks._try_ownership_scope("test-owner") as first:
            assert first and not free("test-owner")
            raise RuntimeError("body failed")
    assert free("test-owner")


def test_projection_publication_lock_covers_read_sync_and_receipt(tmp_path, monkeypatch):
    from management_portal.society_service.lineage import state as lineage_state

    scope = "resource-projection:lineage_test"
    events = []
    def check(event):
        assert not free(scope)
        events.append(event)
    @contextmanager
    def transaction(_):
        check("receipt")
        yield {}
    projection = SimpleNamespace(get=lambda _: (check("read") or {}), transaction=transaction)
    store = SimpleNamespace(lineage_resource_projection=projection)
    monkeypatch.setattr(lineage_state.lineage_aggregate, "lineage_catalog_store", lambda: SimpleNamespace(state_store=store))
    monkeypatch.setattr(lineage_state, "_lineage_dir", lambda _: tmp_path)
    monkeypatch.setattr(lineage_state, "_sync_lineage_resource_identity", lambda _: check("sync"))
    publish = lineage_state._publish_lineage_resource_projection
    publish("lineage_test", committed_revision=1, creation={"revision": 1})
    assert events == ["read", "sync", "receipt"] and free(scope)
    def fail_sync(_):
        raise RuntimeError("sync failed")

    monkeypatch.setattr(lineage_state, "_sync_lineage_resource_identity", fail_sync)
    with pytest.raises(RuntimeError, match="sync failed"):
        publish("lineage_test", committed_revision=2, creation={"revision": 2})
    assert free(scope)
