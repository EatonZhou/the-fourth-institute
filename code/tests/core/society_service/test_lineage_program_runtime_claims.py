"""
:module: operations.runtime
"""
from __future__ import annotations

from tests.support.lineage_program_runtime_claims_test_support import _event, lineage_id
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json

import pytest


from management_portal.society_service.lineage import program_effect_results as lineage_program_effect_results, program_observations as lineage_program_observations, program_occurrences as lineage_program_occurrences, program_runtime as lineage_program_runtime, program_wire_queue as lineage_program_wire_queue; from management_portal.society_service import state_store








def _queue_invocation(lineage_id: str, index: int, **options) -> dict:
    lineage_program_wire_queue.defer_event_for_wire(
        lineage_id, "event_source_pending", "wire_pending", f"cursor_{index}",
        _event(index), policy="queue", **options,
    )
    return lineage_program_wire_queue.pending_wire_deliveries(lineage_id, "wire_pending")[-1]


def test_runtime_transaction_notifies_only_after_a_committed_change(
    lineage_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """运行事务仅在提交实际变更后通知"""
    notifications: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        "management_portal.society_service.changes.lineage_changed",
        lambda changed_id, *, runtime=False: notifications.append(
            (changed_id, runtime)
        ),
    )

    with lineage_program_runtime._runtime_transaction(lineage_id):
        pass
    assert notifications == []

    assert lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        "event_source_notification",
        "cursor_notification",
    )["status"] == "fired"
    assert notifications == [(lineage_id, True)]


def test_pending_delivery_edit_delete_and_reload_preserve_claims(lineage_id: str) -> None:
    """待投递事件编辑删除与重读保留提示覆盖和去重记录"""
    first = _queue_invocation(lineage_id, 1)
    second = _queue_invocation(lineage_id, 2)
    third = _queue_invocation(lineage_id, 3)
    lineage_program_wire_queue.update_pending_wire_delivery(
        lineage_id, "wire_pending", first["delivery_id"],
        prompt="只处理本次任务\n保留换行",
    )
    lineage_program_wire_queue.update_pending_wire_delivery(
        lineage_id, "wire_pending", second["delivery_id"],
        delete=True,
    )
    queued = lineage_program_wire_queue.pending_wire_deliveries(lineage_id, "wire_pending")
    assert [item["delivery_id"] for item in queued] == [first["delivery_id"], third["delivery_id"]]
    assert queued[0]["revision"] == 1
    assert queued[0]["prompt_override"] == "只处理本次任务\n保留换行"
    assert queued[1]["prompt_override"] is None
    claimed = lineage_program_wire_queue.claim_pending_event(lineage_id, "wire_pending")
    assert claimed["prompt_override"] == queued[0]["prompt_override"]
    assert lineage_program_wire_queue.defer_event_for_wire(
        lineage_id, "event_source_pending", "wire_pending", "cursor_2", _event(2),
        policy="queue",
    )["status"] == "duplicate"


@pytest.mark.parametrize("delete", [False, True])
def test_pending_delivery_rejects_inflight_edits(lineage_id: str, delete: bool) -> None:
    """投递中的待投递事件拒绝修改与删除"""
    item = _queue_invocation(lineage_id, 1)
    lineage_program_wire_queue.update_pending_wire_delivery(
        lineage_id, "wire_pending", item["delivery_id"], prompt="new",
    )
    claimed = lineage_program_wire_queue.claim_pending_event(lineage_id, "wire_pending")
    with pytest.raises(ValueError, match="正在投递"):
        lineage_program_wire_queue.update_pending_wire_delivery(
            lineage_id, "wire_pending", item["delivery_id"],
            prompt="late", delete=delete,
        )
    assert lineage_program_wire_queue.finish_pending_event(
        lineage_id, "wire_pending", claimed["dispatch_token"], delivered=False,
    )
    lineage_program_wire_queue.update_pending_wire_delivery(
        lineage_id, "wire_pending", item["delivery_id"], prompt="",
    )
    assert lineage_program_wire_queue.pending_wire_deliveries(
        lineage_id, "wire_pending",
    )[0]["prompt_override"] is None


def test_pending_delivery_removed_latest_cannot_modify_replacement(lineage_id: str) -> None:
    """已被替换事件的旧标识无法修改新事件"""
    item = _queue_invocation(lineage_id, 1)
    lineage_program_wire_queue.defer_event_for_wire(
        lineage_id, "event_source_pending", "wire_pending", "new", _event(2), policy="latest",
    )
    with pytest.raises(KeyError, match="已投递、过期或被替换"):
        lineage_program_wire_queue.update_pending_wire_delivery(
            lineage_id, "wire_pending", item["delivery_id"], delete=True,
        )
    assert len(lineage_program_wire_queue.pending_wire_deliveries(lineage_id, "wire_pending")) == 1


def test_pending_delivery_expires_before_edit(lineage_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """待投递事件到期后拒绝编辑"""
    item = _queue_invocation(lineage_id, 1, expires_after_seconds=1)
    future = datetime.now(timezone.utc) + timedelta(seconds=5)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return future

    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    assert lineage_program_wire_queue.pending_wire_deliveries(lineage_id, "wire_pending") == []
    with pytest.raises(KeyError):
        lineage_program_wire_queue.update_pending_wire_delivery(
            lineage_id, "wire_pending", item["delivery_id"], prompt="late",
        )


def test_pending_delivery_claim_and_delete_are_atomic(lineage_id: str) -> None:
    """待投递事件的认领与删除互斥且原子完成"""
    item = _queue_invocation(lineage_id, 1)

    def delete():
        try:
            return lineage_program_wire_queue.update_pending_wire_delivery(
                lineage_id, "wire_pending", item["delivery_id"], delete=True,
            )
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        deletion = pool.submit(delete)
        claiming = pool.submit(lineage_program_wire_queue.claim_pending_event, lineage_id, "wire_pending")
    assert bool(deletion.result()) != bool(claiming.result())


def test_event_source_budget_counts_one_occurrence_before_fanout(
    lineage_id: str,
) -> None:
    """事件源在分发前按发生次数计费且重复游标不计数"""
    source_id = "event_source_limited"
    first = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:one",
        max_fires=2,
    )
    assert first["status"] == "fired"
    assert first["occurrence_count"] == 1
    assert first["occurrence_count"] == 1
    assert first["remaining_fires"] == 1

    duplicate = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:one",
        max_fires=2,
    )
    assert duplicate["status"] == "duplicate"
    assert duplicate["occurrence_count"] == 1
    assert duplicate["occurrence_count"] == 1

    second = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:two",
        max_fires=2,
    )
    assert second["status"] == "fired"
    assert second["occurrence_count"] == 2
    assert second["occurrence_count"] == 2
    assert second["exhausted"] is True
    exhausted = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:three",
        max_fires=2,
    )
    assert exhausted["status"] == "exhausted"
    assert exhausted["accepted"] is False
    assert exhausted["occurrence_count"] == 2
    assert exhausted["occurrence_count"] == 2


def test_unbounded_event_source_counts_occurrences_and_zero_blocks_all(
    lineage_id: str,
) -> None:
    """无上限事件源累计次数且零上限拒绝全部事件"""
    source_id = "event_source_nullable_limit"
    first = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:unbounded",
        max_fires=None,
    )
    assert first["status"] == "fired"
    assert first["max_fires"] is None
    assert first["accepted"] is True
    assert first["occurrence_count"] == 1
    assert first["remaining_fires"] is None

    duplicate = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:unbounded",
        max_fires=None,
    )
    assert duplicate["status"] == "duplicate"
    assert duplicate["occurrence_count"] == 1

    second = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:another",
        max_fires=None,
    )
    assert second["status"] == "fired"
    assert second["occurrence_count"] == 2
    unbounded_runtime = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": None}},
    )[source_id]
    assert unbounded_runtime["occurrence_count"] == 2
    assert unbounded_runtime["max_fires"] is None
    assert unbounded_runtime["remaining_fires"] is None
    assert unbounded_runtime["exhausted"] is False

    zero_source_id = "event_source_zero_limit"
    blocked = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        zero_source_id,
        "manual:zero",
        max_fires=0,
    )
    assert blocked == {
        "status": "exhausted",
        "accepted": False,
        "occurrence_count": 0,
        "max_fires": 0,
        "remaining_fires": 0,
        "generation": 0,
        "exhausted": True,
    }
    runtime = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {zero_source_id: {"max_fires": 0}},
    )[zero_source_id]
    assert runtime["occurrence_count"] == 0
    assert runtime["max_fires"] == 0
    assert runtime["remaining_fires"] == 0
    assert runtime["exhausted"] is True


def test_event_source_reset_rearms_count_without_replaying_old_cursor(
    lineage_id: str,
) -> None:
    """重置事件源恢复额度并继续拒绝旧游标重放"""
    source_id = "event_source_limited"
    lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:one",
        max_fires=1,
    )
    before = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": 1}},
    )[source_id]
    assert before["state"] == "exhausted"
    assert before["generation"] == 0

    reset = lineage_program_occurrences.reset_event_source_fire_budget(
        lineage_id,
        source_id,
        expected_generation=0,
    )
    assert reset == {
        "status": "reset",
        "occurrence_count": 0,
        "generation": 1,
    }
    after = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": 1}},
    )[source_id]
    assert after["state"] == "listening"
    assert after["occurrence_count"] == 0
    assert after["occurrence_count"] == 0
    assert after["generation"] == 1

    duplicate = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:one",
        max_fires=1,
    )
    assert duplicate["status"] == "duplicate"
    assert duplicate["occurrence_count"] == 0
    assert duplicate["occurrence_count"] == 0
    fresh = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:two",
        max_fires=1,
    )
    assert fresh["status"] == "fired"
    assert fresh["occurrence_count"] == 1
    assert fresh["occurrence_count"] == 1


def test_resident_completion_observer_baselines_history_then_advances_once(
    lineage_id: str,
) -> None:
    """Resident 完成观察先建立历史基线再单次推进"""
    source_id = "event_source_work_finished"
    locator = "resident:resident_aaaaaaaaaaaa"

    historical = lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_before_watch",
        completed_at="2026-07-31T08:00:00Z",
    )
    assert historical["status"] == "baseline"
    assert historical["message_id"] == "message_before_watch"
    assert lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_before_watch",
        completed_at="2026-07-31T08:00:00Z",
    )["status"] == "unchanged"

    fresh = lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_after_watch",
        completed_at="2026-07-31T08:05:00Z",
    )
    assert fresh["status"] == "changed"
    assert fresh["previous_message_id"] == "message_before_watch"
    assert lineage_program_observations.commit_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        previous_message_id="message_before_watch",
        message_id="message_after_watch",
        completed_at="2026-07-31T08:05:00Z",
    )
    assert lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_after_watch",
        completed_at="2026-07-31T08:05:00Z",
    )["status"] == "unchanged"


def test_completion_subscription_baseline_is_dedupe_not_a_fire(
    lineage_id: str,
) -> None:
    """完成订阅基线登记去重游标且不消耗触发次数"""
    source_id = "event_source_persisted_baseline"
    subject_id = "resident_aaaaaaaaaaaa"
    cursor = f"message:{subject_id}:message_before_subscription"
    subscribers = ["wire_first", "wire_second"]

    baseline = (
        lineage_program_observations
        .establish_resident_completion_subscription_baseline(
            lineage_id,
            source_id,
            locator=f"resident:{subject_id}",
            subject_resident_id=subject_id,
            message_id="message_before_subscription",
            completed_at="2026-07-31T08:00:00Z",
            subscriber_ids=subscribers,
        )
    )

    assert baseline["occurrence_added"] is True
    assert baseline["claimed_subscriber_ids"] == subscribers
    assert baseline["occurrence_count"] == 0
    runtime = lineage_program_runtime.read_runtime(lineage_id)
    source = runtime["event_sources"][source_id]
    assert source["fired_cursors"] == [cursor]
    assert source["fire_count"] == 0

    # A later observation of the baseline Message is not a new occurrence.
    duplicate = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        cursor,
        max_fires=1,
    )
    assert duplicate["status"] == "duplicate"
    assert duplicate["occurrence_count"] == 0

    fresh_cursor = f"message:{subject_id}:message_after_subscription"
    fresh = lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        fresh_cursor,
        max_fires=1,
    )
    assert fresh["status"] == "fired"
    assert fresh["occurrence_count"] == 1


def test_resident_completion_observer_preserves_an_empty_initial_baseline(
    lineage_id: str,
) -> None:
    """Resident 完成观察保留空基线并识别首次成功"""
    source_id = "event_source_first_work_finished"
    locator = "resident:resident_bbbbbbbbbbbb"
    baseline = lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
    )
    assert baseline["status"] == "baseline"
    assert baseline["message_id"] == ""

    # Reading the runtime record must not erase the explicit no-completion
    # baseline. The Resident's first future success is therefore observable.
    lineage_program_runtime.read_runtime(lineage_id)
    first_success = lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_first_success",
        completed_at="2026-07-31T09:00:00Z",
    )
    assert first_success["status"] == "changed"
    assert first_success["previous_message_id"] == ""


def test_resident_completion_observer_rebinding_establishes_a_new_baseline(
    lineage_id: str,
) -> None:
    """Resident 完成观察更换目标后重新建立历史基线"""
    source_id = "event_source_rebound_work_finished"
    lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator="resident:resident_aaaaaaaaaaaa",
        message_id="message_a",
    )

    rebound = lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator="resident:resident_bbbbbbbbbbbb",
        message_id="message_b_historical",
    )
    assert rebound["status"] == "baseline"
    assert rebound["message_id"] == "message_b_historical"


def test_resident_completion_cursor_commit_is_atomic_under_concurrency(
    lineage_id: str,
) -> None:
    """并发提交同一 Resident 完成游标仅成功一次"""
    source_id = "event_source_concurrent_work_finished"
    locator = "resident:resident_cccccccccccc"
    lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
    )

    def commit(_index: int) -> bool:
        return lineage_program_observations.commit_resident_completion(
            lineage_id,
            source_id,
            locator=locator,
            previous_message_id="",
            message_id="message_one_success",
            completed_at="2026-07-31T10:00:00Z",
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        committed = list(executor.map(commit, range(16)))

    assert committed.count(True) == 1
    assert committed.count(False) == 15
    assert lineage_program_observations.observe_resident_completion(
        lineage_id,
        source_id,
        locator=locator,
        message_id="message_one_success",
        completed_at="2026-07-31T10:00:00Z",
    )["status"] == "unchanged"


def test_event_source_budget_is_atomic_across_concurrent_occurrences(
    lineage_id: str,
) -> None:
    """并发事件原子占用触发额度且不超过上限"""
    source_id = "event_source_concurrent_limit"

    def claim(index: int) -> dict:
        return lineage_program_occurrences.claim_event_occurrence(
            lineage_id,
            source_id,
            f"manual:{index}",
            max_fires=2,
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(claim, range(24)))

    assert sum(item["status"] == "fired" for item in results) == 2
    assert sum(item["status"] == "exhausted" for item in results) == 22
    view = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": 2}},
    )[source_id]
    assert view["occurrence_count"] == 2
    assert view["occurrence_count"] == 2
    assert view["remaining_fires"] == 0
    assert view["exhausted"] is True


def test_unbounded_event_source_count_is_atomic_across_occurrences(
    lineage_id: str,
) -> None:
    """无上限事件源并发发生次数原子累加"""
    source_id = "event_source_concurrent_unbounded"

    def claim(index: int) -> dict:
        return lineage_program_occurrences.claim_event_occurrence(
            lineage_id,
            source_id,
            f"system:{index}",
            max_fires=None,
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(claim, range(24)))

    assert all(item["status"] == "fired" for item in results)
    assert sorted(item["occurrence_count"] for item in results) == list(
        range(1, 25)
    )
    view = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": None}},
    )[source_id]
    assert view["occurrence_count"] == 24
    assert view["remaining_fires"] is None
    assert view["exhausted"] is False


def test_event_source_runtime_projects_and_resets_latest_delivery_summary(
    lineage_id: str,
) -> None:
    """事件源视图展示最近投递汇总并在重置后清空"""
    source_id = "event_source_delivery_feedback"
    lineage_program_occurrences.claim_event_occurrence(
        lineage_id,
        source_id,
        "manual:delivery-feedback",
        max_fires=2,
    )
    recorded = lineage_program_occurrences.record_event_delivery_summary(
        lineage_id,
        source_id,
        [
            {"status": "sent"},
            {"status": "queued"},
            {"status": "dropped"},
            {"status": "queue_full"},
            {"status": "failed"},
        ],
        event_id="event_delivery_summary",
        trigger_path_id="trigger_path_delivery_summary",
    )

    assert recorded == {
        "at": recorded["at"],
        "total_count": 5,
        "delivered_count": 1,
        "queued_count": 1,
        "dropped_count": 2,
        "failed_count": 1,
        "statuses": {
            "sent": 1,
            "queued": 1,
            "dropped": 1,
            "queue_full": 1,
            "failed": 1,
        },
        "event_id": "event_delivery_summary",
        "trigger_path_id": "trigger_path_delivery_summary",
    }
    projected = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": 2}},
    )[source_id]
    assert projected["last_delivery"] == recorded

    reset = lineage_program_occurrences.reset_event_source_fire_budget(
        lineage_id,
        source_id,
        expected_generation=projected["generation"],
    )
    assert reset["status"] == "reset"
    after_reset = lineage_program_occurrences.event_source_runtime_view(
        lineage_id,
        {source_id: {"max_fires": 2}},
    )[source_id]
    assert after_reset["last_delivery"] == {}


def test_filtered_event_is_not_a_delivery(lineage_id):
    """阀门过滤后送达为零，混合结果只计算实际送达。"""
    from management_portal.society_service.lineage import program_runtime

    for statuses, count in ((["empty"], 0), (["empty", "sent", "queued"], 1)):
        result = lineage_program_occurrences.record_event_delivery_summary(
            lineage_id, "event_filtered", [{"status": status} for status in statuses],
        )
        assert result["delivered_count"] == count
        assert result["statuses"]["empty"] == 1
        legacy = {**result, "delivered_count": count + 1}
        assert program_runtime._last_delivery_state(legacy)["delivered_count"] == count


def test_drop_consumes_occurrence_without_creating_backlog(
    lineage_id: str,
) -> None:
    """丢弃策略消费事件并去重且不创建待投递队列"""
    result = lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:1",
        _event(1),
        policy="drop",
    )

    assert result == {
        "status": "dropped",
        "wire_id": "wire_manual_worker",
        "pending_count": 0,
    }
    assert lineage_program_wire_queue.event_wire_runtime_view(
        lineage_id,
        {"wire_manual_worker": {"unavailable_policy": "drop"}},
    )["wire_manual_worker"]["pending_count"] == 0
    assert lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:1",
        _event(1),
        policy="drop",
    )["status"] == "duplicate"


def test_latest_replaces_waiting_occurrence_and_delivers_newest(
    lineage_id: str,
) -> None:
    """最新策略替换等待事件并只投递最新一条"""
    first = lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:1",
        _event(1),
        policy="latest",
    )
    second = lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:2",
        _event(2),
        policy="latest",
    )

    assert first["status"] == "queued"
    assert second["status"] == "replaced"
    assert second["replaced_count"] == 1
    pending = lineage_program_wire_queue.claim_pending_event(
        lineage_id,
        "wire_manual_worker",
    )
    assert pending is not None
    assert pending["event"]["payload"]["index"] == 2
    assert lineage_program_wire_queue.finish_pending_event(
        lineage_id,
        "wire_manual_worker",
        pending["dispatch_token"],
        delivered=True,
    )
    assert lineage_program_wire_queue.event_wire_runtime_view(
        lineage_id,
        {"wire_manual_worker": {"unavailable_policy": "latest"}},
    )["wire_manual_worker"]["pending_count"] == 0


def test_queue_is_fifo_and_drops_new_arrivals_when_limit_is_full(
    lineage_id: str,
) -> None:
    """队列按先进先出投递且满额时丢弃新事件"""
    statuses = []
    for index in (1, 2, 3):
        statuses.append(
            lineage_program_wire_queue.defer_event_for_wire(
                lineage_id,
                "event_source_manual",
                "wire_manual_worker",
                f"manual:{index}",
                _event(index),
                policy="queue",
                queue_limit=2,
            )
        )

    assert [item["status"] for item in statuses] == [
        "queued",
        "queued",
        "queue_full",
    ]
    assert statuses[-1]["pending_count"] == 2
    delivered_indexes = []
    for _index in range(2):
        pending = lineage_program_wire_queue.claim_pending_event(
            lineage_id,
            "wire_manual_worker",
        )
        assert pending is not None
        delivered_indexes.append(pending["event"]["payload"]["index"])
        assert lineage_program_wire_queue.finish_pending_event(
            lineage_id,
            "wire_manual_worker",
            pending["dispatch_token"],
            delivered=True,
        )
    assert delivered_indexes == [1, 2]


def test_pending_event_dispatch_claim_is_recovered_after_lease(
    lineage_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """待投递事件认领租约到期后可重新认领"""
    class Clock(datetime):
        current = datetime(
            2026,
            8,
            28,
            8,
            0,
            tzinfo=timezone.utc,
        )

        @classmethod
        def now(cls, tz: timezone | None = None) -> datetime:
            current = cls.current
            return current if tz is None else current.astimezone(tz)

    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:recover",
        _event(1),
        policy="queue",
        queue_limit=1,
    )
    first = lineage_program_wire_queue.claim_pending_event(
        lineage_id,
        "wire_manual_worker",
    )
    assert first is not None
    assert lineage_program_wire_queue.claim_pending_event(
        lineage_id,
        "wire_manual_worker",
    ) is None

    Clock.current += timedelta(
        seconds=(
            lineage_program_wire_queue.PENDING_EVENT_DISPATCH_LEASE_SECONDS
            + 1
        )
    )
    recovered = lineage_program_wire_queue.claim_pending_event(
        lineage_id,
        "wire_manual_worker",
    )

    assert recovered is not None
    assert recovered["dispatch_token"] != first["dispatch_token"]
    assert lineage_program_wire_queue.finish_pending_event(
        lineage_id,
        "wire_manual_worker",
        recovered["dispatch_token"],
        delivered=True,
    )


def test_waiting_event_expires_at_configured_ttl(
    lineage_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """等待事件达到配置的存活时限后不再投递"""
    class Clock(datetime):
        current = datetime(
            2026,
            7,
            31,
            8,
            0,
            tzinfo=timezone.utc,
        )

        @classmethod
        def now(cls, tz: timezone | None = None) -> datetime:
            current = cls.current
            return current if tz is None else current.astimezone(tz)

    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    queued = lineage_program_wire_queue.defer_event_for_wire(
        lineage_id,
        "event_source_manual",
        "wire_manual_worker",
        "manual:ttl",
        _event(1),
        policy="latest",
        expires_after_seconds=30,
    )
    assert queued["expires_at"] == "2026-07-31T08:00:30Z"

    Clock.current += timedelta(seconds=31)
    view = lineage_program_wire_queue.event_wire_runtime_view(
        lineage_id,
        {
            "wire_manual_worker": {
                "unavailable_policy": "latest",
                "expires_after_seconds": 30,
            },
        },
    )
    assert view["wire_manual_worker"]["pending_count"] == 0
    assert lineage_program_wire_queue.claim_pending_event(
        lineage_id,
        "wire_manual_worker",
    ) is None


def test_effect_view_reads_terminal_facts_without_a_current_state_copy(lineage_id: str) -> None:
    """Effect 视图直接读取最新终态记录并保留暂停控制"""
    from management_portal.society_service.graph import paths as trigger_paths
    store = state_store.get_lineage_data_store()
    effect_id = "effect_fork_resident"
    for key, status, at in (("first", "succeeded", "2026-10-11T01:00:00Z"),
                            ("second", "failed", "2026-10-11T02:00:00Z")):
        trigger_paths.effect_started(lineage_id, key, {"effect_id": effect_id, "started_at": at})
        trigger_paths.effect_settled(lineage_id, key, {
            "effect_id": effect_id, "status": status, "finished_at": at,
            "outputs": {"diagnostic": key}, "calls": {},
        })
    view = lineage_program_effect_results.effect_runtime_view(lineage_id, {effect_id, "unrelated"})
    # Runtime views include controls even before an Effect has executed.
    assert set(view) == {effect_id, "unrelated"}
    assert view["unrelated"] == {"paused": False, "state": "active", "paused_at": ""}
    assert view[effect_id]["status"] == "failed"
    assert view[effect_id]["outputs"] == {"diagnostic": "second"}
    assert json.loads(json.dumps(view)) == view
    assert view[effect_id]["at"] == "2026-10-11T02:00:00Z"
    assert view[effect_id]["step_id"]
    assert view[effect_id]["trigger_path_id"]
    assert "effects" not in lineage_program_runtime.read_runtime(lineage_id)
    with store.database.read_current() as connection:
        assert connection.execute("SELECT count(*) FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) WHERE p.lineage_id=%s AND s.kind='effect'", (lineage_id,)).fetchone()[0] == 2
    trigger_paths.effect_started(lineage_id, "cancelled", {"effect_id": effect_id, "started_at": "2026-10-11T03:00:00Z"})
    trigger_paths.effect_settled(lineage_id, "cancelled", {
        "effect_id": effect_id, "status": "cancelled", "finished_at": "2026-10-11T03:00:00Z",
        "outputs": {}, "calls": {},
    })
    assert lineage_program_effect_results.effect_runtime_view(lineage_id, {effect_id})[effect_id]["status"] == "cancelled"


def test_runtime_ids_reject_only_empty_long_or_control_characters():
    """运行时 ID 只拒绝空值、超长和控制字符

    存储的 ID（包括事件游标）每次读取都要检查：空值、超过 240 个字符或含 U+0000–U+001F 的被拒绝，
    其余字符（包括 DEL、中文和标点）照常接受，前后空白被去掉。
    """
    for accepted in ("event_1", " cursor:wire_1:0 ", "msg_\x7f", "事件-1", "a" * 240):
        assert lineage_program_runtime._item_id(accepted, field="id") == accepted.strip()
    for rejected in ("", "   ", None, "a" * 241, "event\x00", "event\x1fx", "line\nbreak", "tab\there"):
        with pytest.raises(ValueError):
            lineage_program_runtime._item_id(rejected, field="id")


def test_reservation_uses_its_assigned_instruction(lineage_id):
    from management_portal.society_service import state_store
    from management_portal.society_service.graph import delivery_budget

    db = state_store.get_lineage_data_store().database
    wire, mid = "wire_exact_receipt", "msg_exact_receipt"
    with db.transaction() as c:
        c.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES ('source',%s,'event_source')",
                  (lineage_id,))
        c.execute("INSERT INTO lineage_edges(edge_id,lineage_id,edge_type,source_node_id,target_node_id) "
                  "VALUES(%s,%s,'route','source','source')", (wire, lineage_id))
    own, foreign = "inst_lin_0123456789abcdef0123", "inst_lin_0123456789abcdef0124"
    route = f"route:{lineage_id}:{wire}"
    with db.transaction() as c:
        statement = """INSERT INTO instruction_executions(instruction_id,instruction,scope_kind,scope_id,
            caller,entry,request_key,recovery_key,fingerprint,status,created_at,updated_at,references_json,error_json)
            VALUES(%s,'DeliverMessage','caller',%s,%s,'lineage',%s,%s,'fp','failed',now(),now(),'{}',
            '{"commit_state":"not_committed"}')"""
        for identity, actor, key in ((own, "sender", route), (foreign, "other", route + "_other")):
            c.execute(statement, (identity, actor, actor, "lineage-delivery:" + mid, key))
        delivery_budget.admit(c, lineage_id, wire, 1)
    assert delivery_budget.views(lineage_id, {wire: {"max_messages": 1}})[wire]["remaining_messages"] == 0
    delivery_budget.forget(lineage_id, {wire})
    with db.read() as c:
        rows = c.execute("SELECT instruction_id,recovery_key FROM instruction_executions WHERE instruction_id=ANY(%s)",
                         ([own, foreign],)).fetchall()
    assert {row["instruction_id"]: row["recovery_key"] for row in rows} == {own: "", foreign: route + "_other"}


@pytest.mark.parametrize("protected", ["leased", "blocked"])
def test_latest_only_replaces_waiting_events(lineage_id, protected):
    """Latest coalesces the waiting tail, preserving delivery ownership and unresolved effects."""
    q = lineage_program_wire_queue
    wire = "wire_pending"

    def offer(index):
        return q.defer_event_for_wire(lineage_id, "event_source_pending", wire,
                                      f"cursor_{index}", _event(index), policy="latest")

    offer(1)
    token = q.claim_pending_event(lineage_id, wire)["dispatch_token"]
    if protected == "blocked":
        assert q.finish_pending_event(lineage_id, wire, token, delivered=False,
                                      hold={"error": "ambiguous receipt", "requires_reissue": True})
    assert offer(2)["replaced_count"] == 0
    assert offer(3)["replaced_count"] == 1
    pending = lineage_program_runtime.read_runtime(lineage_id)["event_wires"][wire]["pending_events"]
    assert [item["cursor"] for item in pending] == ["cursor_1", "cursor_3"]
    if protected == "leased":
        assert q.claim_pending_event(lineage_id, wire) is None
        assert q.finish_pending_event(lineage_id, wire, token, delivered=True)
    else:
        assert pending[0]["recovery_blocked"]["requires_reissue"]
    assert q.claim_pending_event(lineage_id, wire)["cursor"] == "cursor_3"


def test_queue_expiry_does_not_steal_an_active_attempt(lineage_id, monkeypatch):
    """A new arrival past the waiting deadline must not invalidate a live dispatch."""
    class Clock(datetime):
        current = datetime.now(timezone.utc)
        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(lineage_program_runtime, "datetime", Clock)
    q = lineage_program_wire_queue
    _queue_invocation(lineage_id, 1, expires_after_seconds=1)
    first = q.claim_pending_event(lineage_id, "wire_pending")
    Clock.current += timedelta(seconds=2)
    _queue_invocation(lineage_id, 2)
    assert q.finish_pending_event(lineage_id, "wire_pending", first["dispatch_token"], delivered=True)
    assert not lineage_program_runtime.read_runtime(lineage_id)["expired_deliveries"]
    assert q.claim_pending_event(lineage_id, "wire_pending")["cursor"] == "cursor_2"


def test_latest_protected_capacity_and_concurrent_claims(lineage_id, monkeypatch):
    """Two dispatchers may contend for one head. Held work cannot grow without bound."""
    from threading import Barrier

    q = lineage_program_wire_queue
    monkeypatch.setattr(q, "MAX_PENDING_EVENTS_PER_WIRE", 2)
    wire = "wire_capacity"

    def offer(index):
        return q.defer_event_for_wire(lineage_id, "event_source_pending", wire,
                                      f"cursor_{index}", _event(index), policy="latest")

    for index in (1, 2):
        assert offer(index)["status"] == "queued"
        barrier = Barrier(2)

        def claim(_):
            barrier.wait(timeout=10)
            return q.claim_pending_event(lineage_id, wire)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(claim, (1, 2)))
        assert claims.count(None) == 1
        winner = next(item for item in claims if item)
        assert q.finish_pending_event(lineage_id, wire, winner["dispatch_token"], delivered=False,
                                      hold={"error": "unconfirmed", "requires_reissue": True})
    assert offer(3)["status"] == "queue_full"
    queue = lineage_program_runtime.read_runtime(lineage_id)["event_wires"][wire]["pending_events"]
    assert [item["cursor"] for item in queue] == ["cursor_1", "cursor_2"]
    assert all(item["recovery_blocked"] for item in queue)
