"""
:module: resident.identity
"""
from __future__ import annotations
from tests.support import society_publication_test_support as pub

from tests.support.execution_layer_test_support import bind_test_execution_owner
from tests.support.directory_fixture_support import directory_owners  # noqa: F401
from pathlib import Path

import pytest

from tests.support.canonical_domain_fixture import canonical_projection
from management_portal.society_service.resident.resource_projection import ResidentResourcePublisher
from management_portal.society_service.state_store import LineageDataStore


def _record(title: str = "Canonical") -> dict:
    return {
        "resident_id": "resident_111111111111",
        "lineage_id": "lineage_222222222222",
        "title": title,
        "owned_workspace_id": "workspace_333333333333",
        "workspace_bindings": [],
    }


def test_outbox_write_rolls_back_with_owning_transaction_contracts(tmp_path, subtests, isolated_portal_case):
    """资源投影 outbox 随所在事务回滚，同一 Resident 的更新合并且旧确认不能删除最新记录"""
    with subtests.test(contract='test_outbox_write_rolls_back_with_owning_transaction'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = LineageDataStore()
        canonical_projection(_record()["resident_id"])

        def fail() -> None:
            store.enqueue_resident_resource_projection('resident_111111111111', _record())
            raise RuntimeError('rollback')
        with pytest.raises(RuntimeError, match='rollback'):
            store.transaction(fail)
        assert store.resident_resource_projection_health()['pending_count'] == 0
    with subtests.test(contract='test_outbox_coalesces_updates_and_stale_ack_cannot_delete_latest'), isolated_portal_case() as case_path:
        tmp_path = case_path
        store = LineageDataStore()
        canonical_projection(_record()["resident_id"])
        resident_id = 'resident_111111111111'
        rev = store.enqueue_resident_resource_projection(resident_id, _record('v1'))
        stale = pub.claim_projection(store)
        updated = store.enqueue_resident_resource_projection(resident_id, _record('v2'))
        assert updated > rev
        assert pub.complete_projection(store, stale)["ready_resident_ids"] == []
        latest = pub.claim_projection(store)
        assert latest[0]['payload']['revision'] == updated
        assert latest[0]['payload']['record']['title'] == 'v2'
        assert pub.complete_projection(store, latest)["completed"] == 1


def test_projection_worker_retries_failure_and_completes_success(
    tmp_path: Path, monkeypatch, request,
) -> None:
    """资源投影 worker 发布失败时保留待发记录并记下错误，之后重试成功"""
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    store = LineageDataStore()
    rid = _record()["resident_id"]
    canonical_projection(rid, title="Canonical")
    store.enqueue_resident_resource_projection(
        "resident_111111111111",
        _record(),
    )

    class FailingProjector:
        @staticmethod
        def sync_resident_resource_bundles(*_args, **_kwargs):
            raise RuntimeError("resource unavailable")

    worker = ResidentResourcePublisher(store, FailingProjector())
    assert pub.publish_batch(worker) == 0
    assert store.resident_resource_projection_health()["pending_count"] == 1
    assert worker.store.resident_resource_projection_health()["last_error"] == "RuntimeError"

    current = {**store.resident_record(rid), "title": "retry"}
    store.put_resident_record(rid, current)
    store.enqueue_resident_resource_projection(rid, current)
    projected: list[dict] = []

    class Projector:
        @staticmethod
        def sync_resident_resource_bundles(records, **_kwargs):
            projected.extend(records)
            return len(records)

    worker = ResidentResourcePublisher(store, Projector())
    assert pub.publish_batch(worker) == 2
    assert projected[-1]["title"] == "retry"
    assert store.resident_resource_projection_health()["pending_count"] == 0

def test_pending_publication_tracks_metadata_changes_and_fences_old_receipts():
    """待发布 Resident 合并元数据变更并拒绝旧确认

    身份、配置或 Session 更新与待发版本在同一事务提交；旧确认不能删除更新后的待发布记录。
    """
    from tests.support.canonical_domain_fixture import canonical_projection
    from management_portal.society_service.state_store import get_lineage_data_store

    resident_id = 'resident_111111111111'
    canonical_projection(resident_id)
    store = get_lineage_data_store()
    record = store.resident_record(resident_id)
    store.enqueue_resident_resource_projection(resident_id, record)
    old = pub.claim_projection(store, resident_id=resident_id)
    store.put_resident_record(resident_id, {**record, 'updated_at': '2026-10-11T00:00:00Z'})
    assert pub.complete_projection(store, old)['ready_resident_ids'] == []
    latest = pub.claim_projection(store, resident_id=resident_id)
    assert latest[0]['payload']['revision'] > old[0]['payload']['revision']
    assert latest[0]['payload']['record']['updated_at'] == '2026-10-11T00:00:00Z'
    assert pub.complete_projection(store, latest)['completed'] == 1


def test_retry_rebuilds_an_older_pending_snapshot_from_current_canonical_facts(tmp_path, monkeypatch, request):
    """Resident 发布重试从当前事实重建快照

    遗留待发快照按当前身份事实重新生成，发布当前标题和时间；不恢复旧内容。
    """
    from tests.support.canonical_domain_fixture import canonical_projection
    from management_portal.society_service.state_store import get_lineage_data_store

    resident_id = 'resident_111111111111'
    canonical_projection(resident_id)
    store = get_lineage_data_store()
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    old = store.resident_record(resident_id)
    store.put_resident_record(resident_id, {**old, 'title': 'Current', 'updated_at': '2026-10-11T00:00:00Z'})
    # An intent persisted before the publisher recovered must not retry its
    # obsolete snapshot forever or restore the obsolete title.
    store.enqueue_resident_resource_projection(resident_id, old)
    published = []
    class Client:
        def sync_resident_resource_bundles(self, records, **kwargs):
            published.extend(records)
    ResidentResourcePublisher(store,Client()).confirm(resident_id)
    assert published[0]["title"] == "Current"
    assert published[0]["updated_at"] == "2026-10-11T00:00:00Z"


@pytest.mark.usefixtures("directory_owners")
def test_delayed_publication_observes_exact_deleted_owner():
    from management_common.tasks.attempts import attempt_scope
    from management_portal.society_service import publication_tasks

    rid = _record()["resident_id"]
    other = "resident_444444444444"
    store = LineageDataStore()
    for identity in (rid, other):
        canonical_projection(identity)
        store.enqueue_resident_resource_projection(identity, store.resident_record(identity))
    claim, = pub.claim_projection(store, resident_id=rid)
    store.remove_residents([{"resident_id": rid, "deleted_at": "2026-09-28T00:00:00Z",
                             "deleted_by": "sample_admin"}])
    # A leased action can still arrive after the committing delete.
    worker = ResidentResourcePublisher(store, object())
    with attempt_scope(claim):
        worker.publish(claim["task_id"], claim["payload"])
    with store.database.transaction() as conn:
        assert publication_tasks.store.finish(conn, claim)
    assert not store.resident_resource_projection_pending(rid)
    assert store.resident_resource_projection_pending(other)
    with pytest.raises(KeyError):
        store.enqueue_resident_resource_projection(rid, _record())
