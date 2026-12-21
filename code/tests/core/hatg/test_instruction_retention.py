"""Recovery windows protect retries without retaining full ISA history.

:module: isa.instructions
:importance: P2
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
import uuid

import pytest

from management_common.portal.database import portal_database
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.store import ExecutionStore
from tests.support.database_test_support import guard_queries

START = "2026-10-01T00:00:00.000Z"
BEFORE = "2026-10-07T23:59:59.999Z"
AFTER = "2026-10-08T00:00:00.001Z"
SCOPE = ("caller", "alice")


@pytest.fixture
def store():
    store = ExecutionStore(portal_database(schema="retention_" + uuid.uuid4().hex[:8]))
    store.install()
    return store


def call(key):
    return InstructionCall("UpdateProviderAccount", {"account_id": "codex_one", "max_concurrency": 2},
                           idempotency_key=key)


def begin(store, key, *, now=START, recovery_key="", caller="alice"):
    return store.begin(instruction_id="inst_exe_" + uuid.uuid4().hex[:20], call=call(key), caller=caller,
                       entry="lineage" if recovery_key else "web", scope=SCOPE, now=now, recovery_key=recovery_key)


def completed(store, key, *, recovery_key="", error=None):
    record, _ = begin(store, key, recovery_key=recovery_key)
    store.finish(record["instruction_id"], status="committed" if error is None else "failed", now=START,
                 result={"resident_id": "resident_0123456789ab"}, error=error)
    return record["instruction_id"]


@contextmanager
def write_queries(store):
    statements = []
    write = store.database.write

    def measured(operation):
        return write(lambda connection: operation(guard_queries(connection, statements=statements)))

    with patch.object(store.database, "write", measured):
        yield statements


def test_first_request_leaves_expiry_to_owner_maintenance(store):
    """An idle owner's next request never performs a history sweep."""
    ident = completed(store, "eligible")
    owner = ExecutionStore(store.database)
    assert begin(owner, "independent", now=AFTER)[1] is False
    assert owner.get(ident)["status"] == "committed"
    assert owner.prune(now=AFTER) == 1
    assert owner.get(ident) is None
    with pytest.raises(InstructionError, match="恢复窗口"):
        begin(owner, "eligible", now=AFTER)


def test_busy_scope_cannot_evict_unexpired_requests(store):
    """高频 ISA 调用不提前淘汰恢复窗口内记录

    同一范围超过旧数量上限后，7天内的原请求仍能返回原执行结果。

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    first = completed(store, "first")
    # More than the former 1024-record ceiling, within one retention window.
    store.database.write(lambda c: c.execute(
        "INSERT INTO instruction_executions "
        "(instruction_id,instruction,scope_kind,scope_id,caller,entry,request_key,fingerprint,status,created_at,updated_at,references_json,error_json) "
        "SELECT 'load-'||n,'UpdateProviderAccount','caller','alice','alice','web','','f','committed',%s,%s,'null','null' "
        "FROM generate_series(1,1100) n", (START, START)))
    assert store.prune(now=BEFORE) == 0
    record, replayed = begin(store, "first", now=BEFORE)
    assert replayed and record["instruction_id"] == first


def test_expired_request_is_fenced_without_retaining_identity_or_response(store):
    """ISA 窗口外旧请求拒绝自动重放

    执行记录到期清理，摘要守卫拒绝旧副作用请求，且不保留原身份或响应。

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    ident = completed(store, "one-side-effect")
    keyed = [completed(store, f"other-{i}") for i in range(15)]
    for _ in range(8):
        completed(store, "")
    assert store.prune(now=BEFORE) == 0
    with write_queries(store) as statements:
        assert store.prune(now=AFTER) == 24
    assert len(statements) <= 4
    with store.database.read() as connection:
        rows = connection.execute("SELECT instruction_id, status FROM instruction_executions").fetchall()
    assert {row[0] for row in rows} == {ident, *keyed}
    assert all(row[1] == "expired" for row in rows)
    assert store.get(ident) is None
    with pytest.raises(InstructionError) as failure:
        begin(store, "one-side-effect", now=AFTER)
    assert failure.value.to_dict()["details"]["reason"] == "idempotency_window_expired"
    assert failure.value.to_dict()["commit_state"] == "unknown"
    with store.database.read() as c:
        row = c.execute("SELECT * FROM instruction_executions WHERE instruction_id=%s", (ident,)).fetchone()
    assert row["status"] == "expired" and len(row["request_key"]) == 64
    assert row["references_json"] is None and row["error_json"] is None
    assert row["caller"] == "" and row["scope_id"] == ""
    assert begin(store, "one-side-effect", now=AFTER, caller="bob")[1] is False


def test_retry_guard_expiry_is_bounded_and_preserves_the_window_boundary(store, monkeypatch):
    """到期摘要分批退役，恰满七天的摘要仍保护原请求。"""
    from management_portal.hatg import store as store_module

    monkeypatch.setattr(store_module, "PRUNE_BATCH_SIZE", 1)
    monkeypatch.setattr(store_module, "PRUNE_MAX_BATCHES", 2)
    completed(store, "guard-boundary")
    assert store.prune(now=AFTER) == 1
    with store.database.transaction() as connection:
        for key in ("old-a", "old-b", "old-c"):
            connection.execute("INSERT INTO instruction_executions (instruction_id,instruction,scope_kind,"
                               "scope_id,caller,entry,request_key,fingerprint,status,created_at,updated_at,"
                               "references_json,error_json) VALUES (%s,'','','','','',%s,'','expired',%s,%s,"
                               "'null','null')", (key, key, START, START))
    now = "2026-10-15T00:00:00.001Z"
    clock = 10_000.0
    monkeypatch.setattr(store_module.time, "monotonic", lambda: clock)
    # Reopen the owner to run maintenance against the existing rows.
    owner = ExecutionStore(store.database)
    owner.prune(now=now)
    with owner.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM instruction_executions WHERE status='expired'").fetchone()[0] == 2
    clock += 61
    owner.prune(now=now)
    with pytest.raises(InstructionError, match="恢复窗口"):
        begin(owner, "guard-boundary", now=now)
    clock += store_module.LONG_LIVED_SWEEP_SECONDS + 1
    after_boundary = "2026-10-15T00:00:00.002Z"
    owner.prune(now=after_boundary)
    assert begin(owner, "guard-boundary", now=after_boundary)[1] is False


def test_equivalent_timestamp_notation_cannot_shorten_seven_day_window(store):
    """执行记录的时间戳换用等价写法不会提前结束 7 天恢复窗口

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    ident = completed(store, "boundary")
    store.database.write(lambda c: c.execute("UPDATE instruction_executions SET updated_at=%s WHERE instruction_id=%s",
                                            ("2026-10-01T00:00:00+00:00", ident)))
    assert store.prune(now="2026-10-08T00:00:00.000Z") == 0
    assert store.prune(now=AFTER) == 1


def test_unknown_results_wait_for_disposition_like_unsettled_executions(store):
    """结果未知、执行中和投影待完成的回执保留到核对完成

    :module: platform.core"""
    active, _ = begin(store, "active")
    pending = completed(store, "projection", error={"code": "instruction.projection_pending", "commit_state": "committed"})
    unknown = completed(store, "interrupted", error={"code": "instruction.failed", "commit_state": "unknown"})
    assert store.prune(now=AFTER) == 0
    assert all(store.get(i) for i in (unknown, active["instruction_id"], pending))
    record, replayed = begin(store, "interrupted", now=AFTER)
    assert replayed and record["error"]["commit_state"] == "unknown"
    with write_queries(store) as statements:
        interrupted, replayed = begin(store, "active", now=AFTER)
    assert replayed and interrupted == store.get(active["instruction_id"])
    assert interrupted["error"]["details"]["reason"] == "interrupted"
    assert len(statements) <= 3


def test_orphaned_executions_wait_for_review(store):
    """无人认领的执行结算为提交状态未知的失败，保留到复查

    :module: platform.core"""
    orphan, _ = begin(store, "orphan")
    others = [begin(store, f"other-{i}")[0]["instruction_id"] for i in range(15)]
    live, _ = begin(store, "live")
    with store.active_execution(live["instruction_id"]) as acquired:
        assert acquired
        with write_queries(store) as statements:
            assert store.settle_interrupted(now="2026-10-01T00:00:01Z") == 16
        assert len(statements) <= 2
        assert store.get(live["instruction_id"])["status"] == "executing"
    with store.database.read() as connection:
        rows = connection.execute(
            "SELECT instruction_id,error_json FROM instruction_executions WHERE status='failed'",
        ).fetchall()
    assert {row[0] for row in rows} == {orphan["instruction_id"], *others}
    assert all(row[1]["details"]["instruction_id"] == row[0] for row in rows)
    settled = store.get(orphan["instruction_id"])
    assert settled["status"] == "failed"
    assert settled["error"]["commit_state"] == "unknown"
    assert settled["error"]["details"]["reason"] == "interrupted"
    assert store.prune(now=AFTER) == 0
    assert store.prune(now="2026-10-08T00:00:02Z") == 0
    record, replayed = begin(store, "orphan", now="2026-10-08T00:32:00Z")
    assert replayed and record["error"]["details"]["requires_resolution"]


def test_live_execution_lock_protects_long_call_across_owner_instances(store):
    """长时间执行持有的锁使其他 owner 实例既不结算它也不允许同键重试

    :module: platform.core"""
    from concurrent.futures import ThreadPoolExecutor
    active, _ = begin(store, "long-call")
    other = ExecutionStore(store.database)
    with store.active_execution(active["instruction_id"]) as acquired:
        assert acquired
        with store.database.read() as connection:
            assert not connection.in_transaction
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(other.settle_interrupted, now=AFTER).result() == 0
            with pytest.raises(InstructionError, match="仍在执行"):
                pool.submit(begin, other, "long-call", now=AFTER).result()
        assert store.get(active["instruction_id"])["status"] == "executing"
    # The dedicated lock connection closes on exit; PostgreSQL observes EOF
    # asynchronously, so wait for that release rather than relying on timing.
    import time
    deadline = time.monotonic() + 5
    while not other.settle_interrupted(now=AFTER):
        assert time.monotonic() < deadline, "closed owner connection kept its lock"
        time.sleep(0.01)
    assert store.get(active["instruction_id"])["status"] == "failed"


def test_unknown_effect_result_stays_pinned_until_ack(store):
    """结果未知的 Effect 调用记录在恢复方确认前不被清理

    :module: platform.core"""
    ident = completed(store, "unknown-effect", recovery_key="effect:unknown",
                      error={"code": "instruction.failed", "commit_state": "unknown"})
    assert store.prune(now=AFTER) == 0
    assert store.release_recovery(caller="alice", recovery_key="effect:unknown", instruction_ids=[ident]) == 1
    assert store.prune(now=AFTER) == 0


def test_effect_dependencies_require_exact_owner_acknowledgement(store):
    """Effect 依赖只由对应恢复所有者释放

    调用者和恢复键都匹配才解除ISA保留保护，重复确认幂等。

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    ident = completed(store, "effect-call", recovery_key="effect:1")
    assert store.prune(now=AFTER) == 0
    assert store.release_recovery(caller="bob", recovery_key="effect:1", instruction_ids=[ident]) == 0
    assert store.release_recovery(caller="alice", recovery_key="effect:other", instruction_ids=[ident]) == 0
    assert store.prune(now=AFTER) == 0
    assert store.release_recovery(caller="alice", recovery_key="effect:1", instruction_ids=[ident]) == 1
    assert store.release_recovery(caller="alice", recovery_key="effect:1", instruction_ids=[ident]) == 0
    assert store.prune(now=AFTER) == 1




def test_recovery_context_survives_transport_and_cannot_be_set_by_web_entry():
    """Effect 恢复上下文可传输且网页不能冒设

    内部上下文传输保留恢复键，网页入口不能注入恢复依赖。

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    context = InstructionContext("alice", "lineage", trigger_path_id="run1", recovery_key="effect:1")
    assert InstructionContext.from_payload(context.to_payload()) == context
    with pytest.raises(InstructionError):
        InstructionContext("alice", "web", recovery_key="effect:1")


def test_recovery_release_rpc_preserves_caller_assertion_and_key(store, monkeypatch):
    """恢复释放 RPC 校验调用者及恢复键

    RPC拒绝错误调用者，匹配所有者确认后才允许清理记录。

    :importance: P1
    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    from types import SimpleNamespace
    from management_portal.hatg import routing, socket_server
    ident = completed(store, "effect-rpc", recovery_key="effect:1")
    monkeypatch.setattr(routing, "kernel_for", lambda *a, **k: SimpleNamespace(store=store))
    params = {"context": InstructionContext("alice", "lineage", recovery_key="effect:1").to_payload(),
              "recovery_release": {"key": "effect:1", "instruction_ids": [ident]}}
    replies = []
    socket_server.serve(params, "ack", replies.append, owner="execution", verified_caller="bob")
    assert not replies[-1]["ok"]
    assert store.prune(now=AFTER) == 0
    socket_server.serve(params, "ack", replies.append, owner="execution", verified_caller="alice")
    assert replies[-1]["result"]["released"] == 1
    assert store.prune(now=AFTER) == 1


def test_expiry_serializes_with_a_retry_without_reexecuting(store):
    """到期清理与同键重试并发时两者串行，重试不会重新执行

    :design: decision_898b8911a2ff, decision_d918ebebc062
    :design-point:
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ident = completed(store, "race")
    barrier = Barrier(2)

    def retry():
        barrier.wait()
        try:
            record, replayed = begin(store, "race", now=AFTER)
            assert replayed and record["instruction_id"] == ident
            return "replayed"
        except InstructionError as exc:
            assert exc.to_dict()["details"]["reason"] == "idempotency_window_expired"
            return "expired"

    def expire():
        barrier.wait()
        return store.prune(now=AFTER)

    with ThreadPoolExecutor(max_workers=2) as pool:
        # Hold a real retry open in this transaction. Another session must be
        # able to expire the other key while leaving the locked receipt intact.
        other = completed(store, "other")
        with store.database.transaction():
            assert begin(store, "race", now=AFTER)[1]
            assert pool.submit(store.prune, now=AFTER).result(timeout=5) == 1
        assert store.get(other) is None
        one, two = pool.submit(retry), pool.submit(expire)
        assert one.result() in {"replayed", "expired"}
        assert two.result() in {0, 1}
    with store.database.read() as c:
        rows = c.execute("SELECT instruction_id FROM instruction_executions WHERE request_key='race'").fetchall()
    assert all(row[0] == ident for row in rows)


def test_key_reusable_at_original_deadline_even_before_second_sweep(store):
    original = completed(store, "expires-on-time")
    store.prune(now=AFTER)
    row, replayed = begin(store, "expires-on-time", now=(datetime.fromisoformat(AFTER) + timedelta(days=8)).isoformat())
    assert not replayed and row["instruction_id"] != original
