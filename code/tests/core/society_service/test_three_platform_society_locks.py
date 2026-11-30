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
from scripts import harness_lineage


def available(path):
    with path.open("a+b") as stream:
        owned = try_lock_descriptor(stream.fileno())
        if owned:
            unlock_descriptor(stream.fileno())
        return owned


@pytest.mark.parametrize("factory,name", [
    (lambda root: harness_lineage.locked(root / "harness.lock"), "harness.lock"),
])
def test_blocking_consumers_preserve_content_and_release_after_failure(tmp_path, factory, name):
    path = tmp_path / name
    path.write_bytes(b"keep")
    with pytest.raises(RuntimeError, match="body failed"):
        with factory(tmp_path):
            assert not available(path)
            raise RuntimeError("body failed")
    assert available(path) and path.read_bytes() == b"keep"


def test_nested_scope_holds_one_file_lock_and_callbacks_wait_for_outer_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(locks, "_ROOT_PROVIDER", lambda: tmp_path)
    events = []
    path = locks._lock_path("test-reentrant")
    with locks._invariant_scope("test-reentrant"):
        with locks._invariant_scope("test-reentrant"):
            assert not available(path)
            locks.defer_until_state_unlock(lambda: events.append(available(path)))
        assert not available(path) and not events
    assert events == [True] and not locks.lock_held()


def test_nonblocking_ownership_does_not_wait_or_release_another_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(locks, "_ROOT_PROVIDER", lambda: tmp_path)
    with pytest.raises(RuntimeError):
        with locks._try_ownership_scope("test-owner") as first:
            assert first
            with locks._try_ownership_scope("test-owner") as second:
                assert not second
            assert not available(locks._lock_path("test-owner"))
            raise RuntimeError("body failed")
    with locks._try_ownership_scope("test-owner") as owned:
        assert owned


@pytest.mark.parametrize("failure", ["acquire", "release"])
def test_file_lock_failure_releases_in_process_scope(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(locks, "_ROOT_PROVIDER", lambda: tmp_path)
    @contextmanager
    def broken(stream):
        if failure == "acquire":
            raise OSError("lock failed")
        yield
        raise OSError("unlock failed")
    monkeypatch.setattr(locks, "lock_stream", broken, raising=False)
    with pytest.raises(OSError):
        with locks._invariant_scope("test-failed-lock"):
            pass
    assert not locks.lock_held()
    record = locks._record("test-failed-lock")
    got = []
    def other_thread():
        got.append(record.lock.acquire(timeout=0.2))
        if got[-1]:
            record.lock.release()
    thread = threading.Thread(target=other_thread)
    thread.start(); thread.join(timeout=1)
    assert got == [True]


def test_projection_publication_lock_covers_read_sync_and_receipt(tmp_path, monkeypatch):
    from management_portal.society_service.lineage import state as lineage_state

    lock_path = tmp_path / "runtime/resource-projection.lock"
    events = []
    def check(event):
        assert not available(lock_path)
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
    assert events == ["read", "sync", "receipt"] and available(lock_path)
    def fail_sync(_):
        raise RuntimeError("sync failed")

    monkeypatch.setattr(lineage_state, "_sync_lineage_resource_identity", fail_sync)
    with pytest.raises(RuntimeError, match="sync failed"):
        publish("lineage_test", committed_revision=2, creation={"revision": 2})
    assert available(lock_path)
