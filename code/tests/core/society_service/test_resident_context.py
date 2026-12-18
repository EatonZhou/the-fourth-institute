"""Resident discovery inside SocietyService (``resident_context``).

The worker syncs the catalog, notices conversation changes and prepares
evidence; the ``resident-summary`` duty holder claims prepared jobs, reads
their evidence and submits summaries; searches answer with the caller's
read access.  Real PostgreSQL; SocietyService reads are replaced.

:module: resident.identity
:importance: P2
"""
from __future__ import annotations

from tests.support.resident_context_test_support import prepare_due
from management_portal.society_service.resident_context import tasks as work
from tests.support.resident_context_test_support import A, B, C, FakeSource, WRITER, _record, _summarize, _turn, context
from queue import Queue
import threading
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from psycopg import sql

from management_common.portal.database import portal_database, portal_database_url
from management_portal.society_service.contracts import operation_contract
from management_portal.society_service.resident_context import domain as discovery_domain
from management_portal.society_service.resident_context.evidence import (
    PROMPT_VERSION,
    SUMMARY_DUTY_REF,
    SUMMARY_INSTRUCTIONS,
)
from management_portal.society_service.resident_context.service import ResidentContext, Settings
from management_portal.society_service.resident_context.source import LineageResidentSource
from management_portal.society_service.resident_context.store import ResidentContextStore
from management_portal.society_service.resident_context.worker import ResidentContextWorker















def test_expired_catalog_worker_cannot_upsert_or_purge_after_takeover(context: ResidentContext) -> None:
    """The lease holder is checked under the same PG write lock as catalog changes."""
    from management_common.tasks import store as tasks
    from management_portal.society_service.resident_context.store import scanner_scope
    old, new = "worker-old", "worker-new"
    tasks.install()
    with tasks.database().transaction() as connection:
        assert tasks.elect(connection, old, 30, owner_service="SocietyService")
        assert not tasks.elect(connection, new, 30, owner_service="SocietyService")
        connection.execute("UPDATE scanner SET lease_until=now() WHERE owner_service='SocietyService'")
        assert tasks.elect(connection, new, 30, owner_service="SocietyService")
    with scanner_scope(old):
        with pytest.raises(RuntimeError, match="current worker lease"):
            context.store.upsert_catalog([_record(A, "stale title")])
        with pytest.raises(RuntimeError, match="current worker lease"):
            context.store.purge([A])
    with scanner_scope(new):
        context.store.upsert_catalog([_record(A, "current title")])
    assert context.store.resident(A)["title"] == "current title"


def test_deleted_resident_cleanup_cancels_summary_and_fences_late_writers(context):
    from management_common.state import deletions

    context.sync_catalog()
    context.store.missing_work_round(A, "completed")
    with context.store.transaction() as c:
        c.execute("INSERT INTO work_summaries(resident_id) VALUES (%s)", (A,))
        deletions.record(c, "resident", A, cause="delete-member", deleted_by="owner")
    for _ in range(2):
        context.store.forget_deleted_residents([A])
    assert context.store.resident(A) is None
    assert context.store.resident(B)
    with context.store.read() as c:
        assert work.latest(c, work.SUMMARY, A)["state"] == "cancelled"
        for table in ("work_summaries", "work_summary_rounds"):
            assert not c.execute(f"SELECT 1 FROM {table} WHERE resident_id=%s", (A,)).fetchone()
    with pytest.raises(PermissionError):
        context.store.missing_work_round(A, "late")
    with pytest.raises(PermissionError):
        context.sync_catalog()


def test_lineage_reading_cleanup_removes_only_its_notification_scope(context):
    from management_common.state import deletions, reads

    removed = "lineage_111111111111"
    other = "lineage_111111111112"
    keys = [reads.notification_key(lid, "event:result") for lid in (removed, other, None)]
    with reads.database().transaction() as c:
        for key in keys:
            reads.set_position(c, "viewer", key, 21)
    deletions.cleanup_routes()["reading:lineage"].handler([dict(kind="lineage", resource_id=removed)], "op")
    with reads.database().read() as c:
        assert [reads.get_position(c, "viewer", key) for key in keys] == [None, 21, 21]


def test_catalog_sync_queues_new_residents_and_deletes_missing_ones(context: ResidentContext) -> None:
    """Resident 目录同步为新 Resident 排队摘要，移除消失的 Resident

    首次同步为每个 Resident 排一份完整摘要；目录不变时不再排队；目录中消失的 Resident 变为非活动并丢弃其任务。

    :design: decision_d19b9909a674
    """
    assert context.sync_catalog()["created"] == 2
    counts = context.store.counts()
    assert (counts["residents"], counts["queued_jobs"]) == (2, 2)
    # An unchanged catalog queues nothing more.
    assert context.sync_catalog() == {"schema": "tfi.resident-context.catalog-sync",
                                      "seen": 2, "created": 0, "changed": 0, "purged": 0}
    context.source.records = context.source.records[:1]
    context.sync_catalog()
    counts = context.store.counts()
    assert (counts["residents"], counts["queued_jobs"]) == (1, 1)
    assert context.store.resident(B)["active"] is False


def test_resident_projection_rebuild_preserves_summary_version_until_authoritative_removal(
    context: ResidentContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清除可重建目录后从 Lineage 重建，不改摘要版本；只有已记录删除才清除事实。

    :risk: no-external-side-effects
    :profiles: local.fixture
    """
    assert context.sync_catalog()["created"] == 2
    _summarize(context, A, "保留的摘要事实")
    monkeypatch.setattr(discovery_domain, "resident_context", lambda: context)

    before = discovery_domain.get_resident_contexts("reader", [A])["residents"][0]
    assert before["title"] == "Lineage 页面 Preview"
    assert before["summary"]["current_focus"] == "保留的摘要事实"
    revision = before["summary_generation"]
    assert revision > 0

    # The catalog is a rebuildable read model. Its row and dependent snapshot
    # can be lost without rewriting the independently owned work summary.
    with context.store.transaction() as connection:
        connection.execute("DELETE FROM residents WHERE resident_id=%s", (A,))
    assert context.store.work_summary(A)["revision"] == revision
    assert context.sync_catalog()["created"] == 1

    rebuilt = discovery_domain.get_resident_contexts("reader", [A])["residents"][0]
    assert rebuilt["title"] == before["title"]
    assert rebuilt["lineage_id"] == before["lineage_id"]
    assert rebuilt["summary"] == before["summary"]
    assert rebuilt["summary_generation"] == revision
    assert rebuilt["summary_stale"] is True

    source = context.source
    source.records = [item for item in source.records if item["resident_id"] != A]
    assert context.sync_catalog()["purged"] == 0
    assert context.store.work_summary(A)["revision"] == revision
    assert discovery_domain.get_resident_contexts("reader", [A])["residents"] == []

    source.records.append(_record(A, "Lineage 页面 Preview"))
    assert context.sync_catalog()["purged"] == 0
    assert discovery_domain.get_resident_contexts("reader", [A])["residents"][0]["summary_generation"] == revision

    source.records = [item for item in source.records if item["resident_id"] != A]
    source.removed.add(A)
    assert context.sync_catalog()["purged"] == 1
    assert context.store.resident(A) is None
    assert context.store.work_summary(A)["revision"] == 0
    assert discovery_domain.get_resident_contexts("reader", [A])["residents"] == []


def test_a_removed_resident_is_forgotten_at_once_and_an_unreadable_one_kept(context: ResidentContext) -> None:
    """已删除的Resident立即清除摘要，未删除但无法读取的Resident保留

    删除的Resident在下一次发现同步时清除摘要；仅无法读取但未删除的Resident保留。

    :design: decision_8fe87d812a4c
    """
    context.source.converse(B, _turn(1, "输入框换行", "已支持 Shift+Enter 换行"), cursor=2)
    context.sync_catalog()
    _summarize(context, B, "对话框输入")
    # Missing without a recorded removal (its Lineage failed to read): kept however long it lasts.
    context.source.records = context.source.records[:1]
    assert context.sync_catalog()["purged"] == 0
    with context.store.transaction() as connection:
        connection.execute("UPDATE residents SET updated_at='2026-01-01T00:00:00Z' WHERE resident_id=%s", (B,))
    assert context.sync_catalog()["purged"] == 0
    assert (context.store.resident(B)["active"], context.store.resident(B)["generation"]) == (False, 1)
    # Back in the catalog, it still has its summary.
    context.source.records.append(_record(B, "Chat composer"))
    context.sync_catalog()
    assert (context.store.resident(B)["active"], context.store.resident(B)["generation"]) == (True, 1)
    # Deleted: its summary goes at the next sync.
    context.source.records = context.source.records[:1]
    context.source.removed.add(B)
    assert context.sync_catalog()["purged"] == 1
    assert context.store.resident(B) is None
    assert context.store.work_summary(B)["revision"] == 0


def test_a_periodic_rebuild_needs_incremental_changes_since_the_last_full_summary(context: ResidentContext) -> None:
    """定期完整重写只针对上次完整重写后有过增量更新的摘要

    完整重写超过 30 天但其间没有增量更新时不排队；有增量更新时以 periodic_full_rebuild 排队。

    :design: decision_8fe87d812a4c
    """
    context.source.converse(A, _turn(1, "PDF 打开慢", "已改为渐进渲染"), cursor=2)
    context.sync_catalog()
    _summarize(context, A, "PDF 预览")
    with context.store.transaction() as connection:
        work.cancel(connection,work.SUMMARY,[A,B],"fixture cleanup")
        connection.execute("UPDATE residents SET prompt_version='another-prompt', rebuilt_at='2026-01-01T00:00:00Z' WHERE resident_id=%s", (A,))
    context.check_resident(A)
    assert context.store.summary_job(A) is None  # Nothing new to rebuild from.
    with context.store.transaction() as connection:
        connection.execute("UPDATE residents SET incremental_generations=3 WHERE resident_id=%s", (A,))
    context.check_resident(A)
    assert (context.store.summary_job(A) or {}).get("reason") == "periodic_full_rebuild"


def test_the_writer_claims_prepared_evidence_and_submits_a_summary(context: ResidentContext) -> None:
    """摘要职责承担者认领已准备的证据并提交摘要

    worker 读对话后任务变为 ready；认领返回写作规则与已完成回合证据；提交后记录承担者的模型与账号、证据游标，删除任务，同一认领不能再次提交。

    :design: decision_d19b9909a674
    """
    context.source.converse(A, _turn(1, "PDF 打开慢", "已把 PDF 预览改为渐进渲染"), cursor=3)
    context.sync_catalog()
    prepared = {item["resident_id"]: item["result"] for item in prepare_due(context, limit=10)}
    assert prepared == {A: "ready", B: "ready"}

    claimed = context.claim_summary_jobs(WRITER, limit=2)
    [first, second] = claimed["jobs"]
    assert claimed["instructions"] == SUMMARY_INSTRUCTIONS
    assert first["input"]["mode"] == "full"
    assert first["input"]["resident"]["resident_id"] == first["resident_id"]
    claim_a = first if first["resident_id"] == A else second
    texts = [item["content"] for item in claim_a["input"]["new_or_rebuild_context"]]
    assert texts == ["PDF 打开慢", "已把 PDF 预览改为渐进渲染"]

    result = context.submit_summary(
        WRITER, claim_a["claim_id"],
        {"current_focus": "PDF 预览渲染", "primary_ownership": ["Lineage Preview"], "extra": "dropped"},
        model_version=f"{WRITER}:codex:gpt-test:medium", account_id="zero",
    )
    assert (result["resident_id"], result["generation"], result["status"]) == (A, 1, "recorded")
    stored = context.store.resident(A)
    assert stored["summary"]["primary_ownership"] == ["Lineage Preview"]
    assert "owned_components" not in stored["summary"]
    assert "extra" not in stored["summary"]
    assert (stored["model_version"], stored["account_id"], stored["prompt_version"]) == (
        f"{WRITER}:codex:gpt-test:medium", "zero", PROMPT_VERSION,
    )
    assert (stored["source_cursor"], stored["stale"]) == (3, False)
    assert context.store.summary_job(A) is None
    # The claim is spent.
    with pytest.raises(KeyError):
        context.submit_summary(WRITER, claim_a["claim_id"], {"current_focus": "again"},
                               model_version="m", account_id="")


def test_the_queue_counts_jobs_by_step(context: ResidentContext) -> None:
    """Resident 发现摘要队列按状态给出份数

    验证摘要队列按可认领、等待读取对话、已认领与搁置给出份数，认领结果中的剩余份数与之一致。
    """
    context.sync_catalog()
    assert context.summary_queue() == {"ready": 0, "waiting": 2, "claimed": 0, "parked": 0}
    prepare_due(context, limit=10)
    assert context.summary_queue()["ready"] == 2
    claimed = context.claim_summary_jobs(WRITER, limit=1)
    assert (claimed["remaining_ready"], claimed["waiting"]) == (1, 0)
    assert context.summary_queue() == {"ready": 1, "waiting": 0, "claimed": 1, "parked": 0}


def _snapshot_payload(turns: list[tuple[str, str, str]]) -> dict:
    """A canonical conversation snapshot of completed turns ``(input id, request, reply)``."""

    messages, states = [], []
    for index, (input_id, request, reply) in enumerate(turns):
        messages += [
            {"message_id": input_id, "role": "user", "content_parts": [{"type": "text", "text": request}],
             "created_at": f"2026-10-05T00:0{index}:00Z"},
            {"message_id": f"{input_id}_reply", "role": "agent", "content_parts": [{"type": "text", "text": reply}],
             "reply_to_message_id": input_id, "created_at": f"2026-10-05T00:0{index}:30Z"},
        ]
        states.append({"message_id": input_id, "state": "completed", "reply_message_ids": [f"{input_id}_reply"]})
    return {"schema": "tfi.resident-messages-state", "cursor": 9, "messages": messages, "input_states": states}


def test_the_summary_writers_own_duty_runs_are_not_its_work(monkeypatch) -> None:
    """摘要承担者执行职责的轮次不算它的工作

    验证 resident-summary 承担者带职责标记的轮次不进入它的对话快照与指纹，其他 Resident 的同类轮次照常保留。
    """
    payload = _snapshot_payload([
        ("msg_duty", "按职责文档写本轮摘要", "提交 3 份"),
        ("msg_task", "检查摘要搜索为什么慢", "向量检索改为进程内运行"),
    ])
    service = SimpleNamespace(resident=SimpleNamespace(
        get_resident_conversation_snapshot=lambda resident_id, actor: dict(payload, resident_id=resident_id),
    ))
    source = LineageResidentSource(service)
    monkeypatch.setattr(LineageResidentSource, "_summary_writer", staticmethod(lambda: WRITER))
    monkeypatch.setattr(LineageResidentSource, "_business_ref", staticmethod(
        lambda resident_id, message_id: SUMMARY_DUTY_REF if message_id == "msg_duty" else "",
    ))

    writer = source.conversation_snapshot(WRITER)
    assert [item["content"] for item in writer["messages"]] == ["检查摘要搜索为什么慢", "向量检索改为进程内运行"]
    # Only the writer's runs are the duty; anyone else's marked turn is work.
    other = source.conversation_snapshot(A)
    assert len(other["messages"]) == 4
    assert writer["fingerprint"] != other["fingerprint"]


def test_an_empty_summary_is_refused_and_the_claim_kept(context: ResidentContext) -> None:
    """空摘要被拒绝，认领保留

    没有任何字段内容的摘要提交报错，认领仍可重新提交。

    :design: decision_d19b9909a674
    """
    context.sync_catalog()
    prepare_due(context, limit=10)
    [claim] = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    with pytest.raises(ValueError):
        context.submit_summary(WRITER, claim["claim_id"], {"current_focus": ""}, model_version="m", account_id="")
    recorded = context.submit_summary(WRITER, claim["claim_id"], {"current_focus": "PDF 预览"},
                                      model_version="m", account_id="")
    assert recorded["resident_id"] == claim["resident_id"]


def test_a_summary_reporting_test_counts_is_refused(context: ResidentContext) -> None:
    """写测试数量的摘要被拒绝

    摘要中出现“71 项测试通过”“181 passed”这类测试数量时提交报错并保留认领；只写实验结果的摘要正常记录。

    :design: decision_8fe87d812a4c
    """
    context.sync_catalog()
    prepare_due(context, limit=10)
    [claim] = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    for result in ("修复恢复预算，71 项测试通过", "修复恢复预算，181 passed、54 subtests passed"):
        with pytest.raises(ValueError, match="测试数量"):
            context.submit_summary(WRITER, claim["claim_id"], {"current_focus": "恢复预算", "recent_results": [result]},
                                   model_version="m", account_id="")
    recorded = context.submit_summary(
        WRITER, claim["claim_id"],
        {"current_focus": "恢复预算", "recent_results": ["修复恢复预算，12 个样本通过质量验收"]},
        model_version="m", account_id="",
    )
    assert recorded["status"] == "recorded"


def test_new_turns_without_completed_work_only_record_pending_requests(context: ResidentContext) -> None:
    """没有新完成工作的对话变化只记录待处理请求

    增量任务读到的新回合尚未完成时不交给写作者：保留原摘要与原写作者，只更新 pending_requests 与游标。

    :design: decision_d19b9909a674
    """
    context.source.converse(A, _turn(1, "PDF 打开慢", "已改为渐进渲染"), cursor=3)
    context.sync_catalog()
    _summarize(context, A, "PDF 预览")
    with context.store.transaction() as connection:
        connection.execute("UPDATE residents SET prompt_version='another-prompt' WHERE resident_id=%s", (A,))
    # A new request that has not finished: no writer is needed.
    context.source.converse(A, _turn(1, "PDF 打开慢", "已改为渐进渲染") + _turn(2, "再加缩放", "", "running"), cursor=5)
    context.store.enqueue(A, mode="incremental", reason="context_cursor_advanced")
    [result] = [item for item in prepare_due(context, limit=10) if item["resident_id"] == A]
    assert result["result"] == "pending_recorded"
    stored = context.store.resident(A)
    assert stored["summary"]["current_focus"] == "PDF 预览"
    assert [item["request"] for item in stored["summary"]["pending_requests"]] == ["再加缩放"]
    assert stored["source_cursor"] == 5 and stored["generation"] == 2
    # The stable text keeps the writer that wrote it.
    assert stored["model_version"] == f"{WRITER}:codex:gpt-test:medium"


def test_a_claim_belongs_to_its_holder_and_expires_back_to_ready(context: ResidentContext) -> None:
    """摘要认领只属于认领者，租约到期退回待认领

    其他 Resident 不能提交别人的认领；租约过期后任务回到 ready，旧认领失效，可被重新认领。

    :design: decision_d19b9909a674
    """
    context.sync_catalog()
    prepare_due(context, limit=10)
    [claim] = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    with pytest.raises(PermissionError):
        context.submit_summary("resident_ffffffffffff", claim["claim_id"], {"current_focus": "x"},
                               model_version="m", account_id="")
    with context.store.transaction() as connection:
        connection.execute(f"UPDATE {work.table()} SET lease_until='2000-01-01T00:00:00Z' WHERE kind='resident-summary' AND progress->>'claim_id'=%s" ,
                           (claim["claim_id"],))
    with pytest.raises(KeyError):
        context.submit_summary(WRITER, claim["claim_id"], {"current_focus": "x"}, model_version="m", account_id="")
    assert len(context.claim_summary_jobs(WRITER, limit=10)["jobs"]) == 2


def test_new_messages_replace_unclaimed_evidence_but_not_a_claim(context: ResidentContext) -> None:
    """新消息作废未认领的证据，不打断已认领的写作

    对话变化时 ready 任务回到 queued 并清空证据、保留 full 模式；已认领任务保持 claimed。

    :design: decision_d19b9909a674
    """
    context.sync_catalog()
    prepare_due(context, limit=10)
    [claim] = context.claim_summary_jobs(WRITER, limit=1)["jobs"]
    other = B if claim["resident_id"] == A else A
    context.store.enqueue(other, mode="incremental", reason="conversation_messages_changed")
    context.store.enqueue(claim["resident_id"], mode="incremental", reason="conversation_messages_changed")
    jobs = {rid: context.store.summary_job(rid) for rid in (A, B)}
    assert (jobs[other]["status"], jobs[other]["evidence_json"], jobs[other]["mode"]) == ("queued", {}, "full")
    assert jobs[claim["resident_id"]]["status"] == "claimed"


def test_a_released_job_backs_off_then_parks_until_its_conversation_changes(context: ResidentContext) -> None:
    """放弃的摘要任务退避重试，多次失败后搁置到对话变化

    达到最大尝试次数后任务搁置为 failed；相同对话不唤醒，新对话唤醒并重置尝试次数。

    :design: decision_d19b9909a674
    """
    context.source.records = context.source.records[:1]
    context.source.converse(A, _turn(1, "PDF 打开慢", "已改"), cursor=3)
    context.sync_catalog()
    for expected in ("retry", "parked"):
        with context.store.transaction() as connection:
            connection.execute(f"UPDATE {work.table()} SET next_attempt_at='2000-01-01T00:00:00Z' WHERE subject=%s AND kind='resident-summary'", (A,))
        prepare_due(context)
        [claim] = context.claim_summary_jobs(WRITER)["jobs"]
        assert context.release_summary_job(WRITER, claim["claim_id"], "证据不足")["status"] == expected
    assert context.store.summary_job(A)["status"] == "failed"
    # The same conversation does not revive it; a changed one does.
    context.check_resident(A)
    assert context.store.summary_job(A)["status"] == "failed"
    context.source.converse(A, _turn(1, "PDF 打开慢", "已改") + _turn(2, "缩放卡", "已修"), cursor=6)
    context.check_resident(A)
    job = context.store.summary_job(A)
    assert (job["status"], job["attempts"]) == ("queued", 0)


def test_a_claim_is_bounded_by_its_evidence_size(context: ResidentContext) -> None:
    """一次认领受证据总量限制

    证据总量超过预算时一次只给一份，返回剩余可认领份数。

    :design: decision_d19b9909a674
    """
    long_reply = "渐进渲染" * 2000
    context.source.converse(A, _turn(1, "PDF 打开慢", long_reply), cursor=3)
    context.source.converse(B, _turn(1, "缩进丢失", long_reply), cursor=3)
    context.sync_catalog()
    prepare_due(context, limit=10)
    first = context.claim_summary_jobs(WRITER, limit=10)
    assert len(first["jobs"]) == 1 and first["remaining_ready"] == 1


def test_a_claim_without_a_count_takes_every_ready_job() -> None:
    """省略份数时认领全部可认领的摘要

    不传 limit 时一次认领全部可认领的份数，没有固定份数上限；证据总量预算仍然生效。

    :design: decision_d19b9909a674
    """
    source = FakeSource()
    source.records = [_record(f"resident_{index:012x}", f"Resident {index}") for index in range(1, 13)]
    for record in source.records:
        source.converse(record["resident_id"], _turn(1, "PDF 打开慢", "已改"), cursor=3)
    context = ResidentContext(
        store=ResidentContextStore(), source=source,
        settings=Settings(debounce_seconds=0, evidence_budget_chars=1_000_000),
    )
    context.sync_catalog()
    prepare_due(context, limit=20)
    claimed = context.claim_summary_jobs(WRITER)
    assert len(claimed["jobs"]) == 12 and claimed["remaining_ready"] == 0


@pytest.mark.parametrize("method", ["search_residents", "resident_routing_candidates"])
def test_discovery_scope_and_visible_limits(context, monkeypatch, method):
    """空范围不扩大，前排不可读候选不占用返回名额。"""
    from management_portal.society_service.resident_context import domain

    context.sync_catalog()
    monkeypatch.setattr(domain, "resident_context", lambda: context)
    search = getattr(domain, method)
    args = dict(actor="CASE-A", query="chat", limit=1)
    assert search(**args)["results"][0]["resident_id"] == B
    assert search(**args, resident_ids=[B])["results"][0]["resident_id"] == B
    with monkeypatch.context() as patch:
        patch.setattr(context.store, "documents", lambda *_: pytest.fail("empty scope read the catalog"))
        for scope in ([], ["  "]):
            assert search(**args, resident_ids=scope)["results"] == []
    docs = [{"resident_id": f"resident_{i:012x}", "title": "chat"} for i in range(80)]
    docs.append({"resident_id": B, "title": "chat team"})
    context.source.visible = {B}
    monkeypatch.setattr(context, "_discovery_documents", lambda *_: docs)
    assert search(**args)["results"][0]["resident_id"] == B


def test_lexical_search_respects_callers_read_access(context: ResidentContext) -> None:
    """Resident 搜索只返回调用者可读的词语匹配结果

    :module: resident.workspace-memory"""
    context.source.records.append(_record(C, "Paper reader", "论文阅读"))
    context.sync_catalog()
    _summarize(context, A, "Lineage 页面 Preview 的 PDF 预览")
    result = context.search(actor="CASE-A", query="Lineage 页面 Preview PDF 慢", limit=3)
    assert result["results"][0]["resident_id"] == A
    assert result["retrieval"] == "lexical"
    assert set(result["results"][0]["retrieval_sources"]) == {"lexical"}
    context.source.visible = {B, C}
    assert A not in [item["resident_id"] for item in context.search(actor="guest", query="Lineage Preview PDF")["results"]]


def test_routing_recall_interleaves_ranked_title_and_ownership_matches(context: ResidentContext) -> None:
    """路由召回交错合并排名、标题与负责范围匹配

    负责范围匹配请求的 Resident 进入召回首位；目录搜索按标题匹配并报告可见总数。

    :design: decision_d19b9909a674
    """
    context.sync_catalog()
    _summarize(context, B, "对话框缩进")
    result = context.routing_candidates(actor="CASE-A", query="对话框缩进格式发出去后没有了", limit=5)
    assert result["results"][0]["resident_id"] == B
    directory = context.search_directory(actor="CASE-A", query="chat")
    assert [item["resident_id"] for item in directory["results"]] == [B]
    assert directory["total_visible"] == 2


def test_contexts_and_rebuilds_answer_with_the_callers_read_access(context: ResidentContext) -> None:
    """Resident 上下文批读不设旧 128 上限，读取与重建始终按当前调用者权限过滤

    :module: resident.workspace-memory"""
    context.sync_catalog()
    context.source.visible = {A}
    assert [item["resident_id"] for item in context.contexts(actor="u", resident_ids=[A, B])["residents"]] == [A]
    with pytest.raises(PermissionError):
        context.request_rebuild(actor="u", resident_id=B)
    assert context.request_rebuild(actor="u", resident_id=A, reason="职责调整")["queued"] is True
    assert context.store.summary_job(A)["reason"] == "manual:职责调整"
    requested = [f"resident_{index:012x}" for index in range(129)]
    context.source.records.extend(_record(rid, "Batch fixture") for rid in requested)
    context.sync_catalog()
    context.source.visible = {A, requested[-1]}
    result = context.contexts(actor="u", resident_ids=[A, B, *requested])
    assert [item["resident_id"] for item in result["residents"]] == [A, requested[-1]]
    # A later request must recheck access, including identities beyond the old cap.
    context.source.visible = {A}
    assert context.contexts(actor="u", resident_ids=requested)["residents"] == []
    with pytest.raises(PermissionError):
        context.request_rebuild(actor="u", resident_id=requested[-1])


def test_the_worker_pass_syncs_and_prepares(context: ResidentContext, monkeypatch, caplog) -> None:
    """A catalog commit syncs metadata; a conversation commit checks only changed Residents.

    A failed snapshot is logged and retried after its backoff, even with no further commits.
    """
    from management_common.state import changes
    from management_common.tasks import store as tasks
    from management_portal.society_service.resident_context import worker as worker_module

    tasks.install()
    scanner = SimpleNamespace(owner="test:1", leader=True)
    with tasks.database().transaction() as connection:
        assert tasks.elect(connection, scanner.owner, 90, owner_service="SocietyService")
    context.source.records.append(_record(C, "Idle"))
    worker = ResidentContextWorker(scanner, context)
    society = portal_database(schema="society")
    observed = Queue()
    snapshot = context.source.conversation_snapshot
    discover = context.source.discover
    fail_once = set()
    now = [0]
    monkeypatch.setattr(worker_module, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def read_snapshot(rid):
        if rid in fail_once:
            fail_once.remove(rid)
            observed.put(("failed", rid))
            raise RuntimeError("test snapshot temporarily unavailable")
        observed.put(("checked", rid))
        return snapshot(rid)

    def read_catalog():
        observed.put(("catalog", None))
        return discover()

    monkeypatch.setattr(context.source, "conversation_snapshot", read_snapshot)
    monkeypatch.setattr(context.source, "discover", read_catalog)
    with psycopg.connect(society.dsn, autocommit=True) as listener:
        listener.execute("LISTEN tfi_changes")
        worker.start()
        try:
            assert [observed.get(timeout=10) for _ in range(4)] == [
                ("catalog", None), ("checked", A), ("checked", B), ("checked", C)]
            context.source.records[0]["lineage_title"] = "Renamed"
            with society.transaction() as conn:
                conn.execute("INSERT INTO lineages(lineage_id,title) VALUES (%s,'Renamed')",
                             (context.source.records[0]["lineage_id"],))
            assert observed.get(timeout=10) == ("catalog", None)

            fail_once.add(A)
            with society.transaction() as conn:
                for rid in (A, B):
                    conn.execute("INSERT INTO conversation_states(resident_id) VALUES (%s)", (rid,))
                    conn.execute("""INSERT INTO conversation_events(resident_id,cursor,event_type,
                        subject_id,occurred_at,payload_json) VALUES (%s,1,'changed','message',now(),'{}')""", (rid,))
            assert observed.get(timeout=10) == ("failed", A)
            assert observed.get(timeout=10) == ("checked", B)
            now[0] = 31
            assert observed.get(timeout=10) == ("checked", A)
            assert context.store.resident(A)["lineage_title"] == "Renamed"
            notifications = {notice.payload for notice in listener.notifies(timeout=1)}
            assert {changes.schema() + ":stream:" + stream for stream in ("lineage-catalog", "conversation")} <= notifications
        finally:
            worker.stop()
    assert "Resident discovery check failed for " + A in caplog.text
    assert "test snapshot temporarily unavailable" in caplog.text
    assert observed.empty()
    prepare_due(context)
    assert context.store.counts()["ready_jobs"] == 3


def test_searches_run_in_the_service_process_and_the_rest_in_the_read_pool(monkeypatch) -> None:
    """Resident 搜索在 SocietyService 主进程执行，其余读取进只读进程池

    search_residents 与 resident_routing_candidates 标记 in_process，绕过只读进程池；目录与摘要读取仍进进程池。

    :design: decision_d19b9909a674
    """
    from management_portal.society_service import server

    for method in ("search_residents", "resident_routing_candidates"):
        operation = operation_contract("resident", method)
        assert (operation.mode, operation.in_process) == ("read", True)
    for method in ("search_resident_directory", "get_resident_contexts"):
        assert operation_contract("resident", method).in_process is False

    served = []
    monkeypatch.setattr(discovery_domain, "resident_context", lambda: SimpleNamespace(
        search=lambda **kwargs: served.append(("process", kwargs)) or {"results": []},
        contexts=lambda **kwargs: {"residents": []},
    ))
    fake_server = SimpleNamespace(
        read_pool=SimpleNamespace(workers=4, call=lambda params: served.append(("pool", params["name"])) or {}),
        _finish_changes=lambda changes, domain="": None,
    )
    server.SocietyServiceServer._domain_call(fake_server, {
        "domain": "resident", "name": "search_residents", "args": ["CASE-A", "PDF"], "kwargs": {},
    })
    server.SocietyServiceServer._domain_call(fake_server, {
        "domain": "resident", "name": "get_resident_contexts", "args": ["CASE-A", [A]], "kwargs": {},
    })
    assert [kind for kind, _ in served] == ["process", "pool"]


def test_a_starting_process_does_not_lock_tables_of_an_existing_schema() -> None:
    """Resident 上下文存储在已有 schema 上启动时不加表锁，不被进行中的写入阻塞"""
    database = portal_database(schema=f"context_start_{uuid.uuid4().hex[:8]}")
    ResidentContextStore(database=database).install()
    with psycopg.connect(portal_database_url()) as writer:
        writer.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(database.schema)))
        writer.execute("LOCK TABLE residents IN ROW EXCLUSIVE MODE")
        starting = threading.Thread(target=ResidentContextStore(database=database).install)
        starting.start()
        starting.join(5)
        blocked = starting.is_alive()
        writer.rollback()
        starting.join()
    assert not blocked
