"""
:module: workflow.wall
"""
from __future__ import annotations

import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor


from management_portal.society_service import changes, invariant_locks; from management_portal.society_service.lineage import state as lineage_state
from management_portal.society_service.lineage import aggregate as lineage_aggregate
from tests.support.hatg_projection_receipts_test_support import execution_record, projection_fixture, submit  # noqa: F401
from tests.support.isa_test_support import isolated_instruction_store  # noqa: F401 - fixture


def test_projection_retry_and_a_concurrent_commit_publish_in_order_and_end_current(
    projection_fixture, monkeypatch, record_property
):
    """投影补齐与并发提交按顺序发布并以当前状态结束

    验证投影补齐发布期间另一次提交到达时，两次发布依次进行，最后一次发布携带当前状态，补齐后执行记录不再待确认。

    Publications of one Lineage are serialized; the last one carries the current state."""

    from management_portal.society_service.family.resource_projection import FamilyResourceProjectionWorker
    before, request, _records = projection_fixture
    original_sync = lineage_state._sync_lineage_resource_identity
    paused, release = threading.Event(), threading.Event()
    published = []
    revision = before["revision"] + 1

    def publish(projection):
        assert not invariant_locks.lock_held()
        if projection["revision"] == revision:
            paused.set()
            assert release.wait(10)
        original_sync(projection)
        published.append(projection["revision"])

    monkeypatch.setattr(lineage_state, "_sync_lineage_resource_identity", publish)
    submit(request).raise_for_error()
    worker = FamilyResourceProjectionWorker()
    with ThreadPoolExecutor(max_workers=1) as executor:
        publication = executor.submit(worker.reconcile)
        try:
            assert paused.wait(10)
            submit({**request, "idempotency_key": "newer", "description": "newer"}).raise_for_error()
            assert lineage_aggregate.read_lineage_state(before["lineage_id"])["revision"] == revision + 1
            assert published == []
        finally:
            release.set()
        assert publication.result(timeout=10) == 1
    assert worker.reconcile() == 1
    assert published == [revision, revision + 1]
    assert submit(request).replayed
    assert worker.reconcile() == 0
