"""Instruction kernel and routing (decision_898b8911a2ff “指令格式”“执行原则”“执行位置”).

A fake ExecutionService binding stands in for a real owner so the kernel's own
rules are tested without domain behavior: optional idempotency, optional
version tokens, streaming, argument validation and routing to the owner.

:module: isa.instructions
:importance: P2
"""

from __future__ import annotations
from tests.support.hatg_isa_kernel_test_support import CONTEXT, OWNER, fake, kernel, scheduler_call
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path

import uuid
from datetime import datetime, timezone

import pytest

from management_portal.hatg import kernel as kernel_module, routing
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding












def test_mutation_without_idempotency_key_runs_every_time(kernel, fake):
    """不带 idempotency_key 的写指令每次调用都执行并得到新的 instruction_id"""
    first = kernel.execute(scheduler_call(), CONTEXT)
    second = kernel.execute(scheduler_call(), CONTEXT)
    assert (first.status, second.status) == ("committed", "committed")
    assert not first.replayed and not second.replayed
    assert len(fake.calls) == 2
    assert first.instruction_id != second.instruction_id
    assert first.instruction_id.startswith("inst_exe_")


def test_same_idempotency_key_replays_the_first_result(kernel, fake):
    """相同 idempotency_key 的重复调用回放首次结果，不再执行处理函数"""
    first = kernel.execute(scheduler_call(idempotency_key="k-1"), CONTEXT)
    again = kernel.execute(scheduler_call(idempotency_key="k-1"), CONTEXT)
    assert first.status == again.status == "committed"
    assert again.replayed is True
    assert again.instruction_id == first.instruction_id
    assert len(fake.calls) == 1


def test_same_key_with_different_arguments_is_an_idempotency_conflict(kernel, fake):
    """相同 idempotency_key 配不同参数时返回 instruction.idempotency_conflict"""
    kernel.execute(scheduler_call(idempotency_key="k-2"), CONTEXT)
    changed = scheduler_call(idempotency_key="k-2")
    changed = InstructionCall(
        instruction=changed.instruction,
        arguments={**changed.arguments, "max_concurrency": 9},
        idempotency_key=changed.idempotency_key,
    )
    result = kernel.execute(changed, CONTEXT)
    assert result.status == "failed"
    assert result.error["code"] == "instruction.idempotency_conflict"
    assert len(fake.calls) == 1


def test_keys_are_per_caller(kernel, fake):
    """idempotency_key 按调用者区分，不同调用者用同一个键各自执行"""
    kernel.execute(scheduler_call(idempotency_key="shared"), CONTEXT)
    other = kernel.execute(scheduler_call(idempotency_key="shared"), InstructionContext(caller="bob", entry="web"))
    assert other.status == "committed" and not other.replayed
    assert len(fake.calls) == 2


def test_expected_version_is_optional_and_compared_when_given(kernel, fake):
    """给出 expected_version 时与当前版本比较，过期版本返回冲突且不执行"""
    fake.versions["acct_one"] = 7
    stale = kernel.execute(scheduler_call(expected_version={"acct_one": 6}), CONTEXT)
    assert stale.status == "failed"
    assert stale.error["code"] == "instruction.version_conflict"
    assert stale.error["details"]["current_version"] == 7
    assert fake.calls == []
    current = kernel.execute(scheduler_call(expected_version={"acct_one": 7}), CONTEXT)
    assert current.status == "committed"
    # An object whose owner compares its own token is passed through.
    delegated = kernel.execute(scheduler_call(expected_version={"acct_two": "opaque"}), CONTEXT)
    assert delegated.status == "committed"
    # A token naming an object other than the call's target is never compared:
    # a version conflict must not reveal another object's version.
    fake.versions["acct_other"] = 9
    other = kernel.execute(scheduler_call(expected_version={"acct_other": 1}), CONTEXT)
    assert other.status == "committed"
    assert len(fake.calls) == 3


def test_read_reports_explicit_deadline_during_authorization(kernel, monkeypatch):
    from management_common.postgres.admission import permit
    from threading import Semaphore

    def authorize(*args):
        with permit(Semaphore(0), stage="domain_limit", timeout=0):
            pytest.fail("saturated authorization read was admitted")
    monkeypatch.setattr(kernel, "_authorize", authorize)
    call = InstructionCall.from_payload({"instruction": "GetUsage",
                                         "arguments": {"period": "today", "group_by": "resident"}})
    result = kernel.execute(call, CONTEXT)
    assert result.error["code"] == "instruction.owner_unavailable"
    assert result.error["details"]["reason"] == "database.busy"
    assert result.error["details"]["read_stage"] == "domain_limit"
    assert result.error["retryable"] and result.error["commit_state"] == "not_committed"


def test_scoped_read_validates_access_without_acquiring_a_lifecycle_lease(kernel, monkeypatch):
    from dataclasses import replace
    from management_common.resource.lifecycle import LifecycleStore

    store = LifecycleStore()
    store.install()
    scope = store.open("read-scope", actor=CONTEXT.caller, run_id="test-run", case_id="read-scope")
    monkeypatch.setattr(LifecycleStore, "owner_lease",
                        lambda *args: pytest.fail("read requested an owner lease"))
    call = InstructionCall.from_payload({"instruction": "GetUsage",
                                         "arguments": {"period": "today", "group_by": "resident"}})
    context = replace(CONTEXT, resource_lifecycle_id=scope)
    assert kernel.execute(call, context).status == "committed"
    assert kernel.execute(call, replace(context, caller="foreign")).status == "failed"
    store.request_close(scope)
    assert kernel.execute(call, context).status == "failed"


def test_reads_run_without_execution_records(kernel, fake):
    """读指令不记录执行，带 idempotency_key 也每次重新执行"""
    result = kernel.execute(InstructionCall.from_payload({
        "instruction": "GetUsage", "arguments": {"period": "today", "group_by": "resident"},
        "idempotency_key": "ignored-for-reads",
    }), CONTEXT)
    again = kernel.execute(InstructionCall.from_payload({
        "instruction": "GetUsage", "arguments": {"period": "today", "group_by": "resident"},
        "idempotency_key": "ignored-for-reads",
    }), CONTEXT)
    assert result.status == again.status == "committed"
    assert not again.replayed
    assert len(fake.calls) == 2


def test_arguments_are_validated_before_the_handler(kernel, fake):
    """缺少必填参数或带未知参数的调用在进入处理函数前被拒绝"""
    missing = kernel.execute(InstructionCall.from_payload({
        "instruction": "UpdateProviderAccount", "arguments": {"account_id": "acct_one"},
    }), CONTEXT)
    unknown = kernel.execute(InstructionCall.from_payload({
        "instruction": "GetUsage", "arguments": {"period": "today", "group_by": "resident", "extra": 1},
    }), CONTEXT)
    assert missing.error["code"] == unknown.error["code"] == "instruction.invalid_arguments"
    assert fake.calls == []


def test_kernel_rejects_bindings_that_miss_or_borrow_instructions(fake):
    """指令内核拒绝缺少自身指令实现或实现了其他 owner 指令的绑定"""
    binding = fake.binding()
    binding.handlers.pop("GetUsage")
    with pytest.raises(RuntimeError, match="GetUsage"):
        InstructionKernel(binding, store=None)
    binding = fake.binding()
    binding.handlers["GetLineage"] = lambda invocation: {}
    with pytest.raises(RuntimeError, match="GetLineage"):
        InstructionKernel(binding, store=None)


def test_a_handler_for_an_instruction_the_catalog_removed_is_ignored(fake):
    """目录未声明的处理函数不能从指令入口调用。"""
    binding = fake.binding()
    binding.handlers["DeletedInstruction"] = lambda invocation: {}
    owner = InstructionKernel(binding, store=None)
    result = owner.execute(InstructionCall.from_payload({
        "instruction": "DeletedInstruction", "arguments": {},
    }), CONTEXT)
    assert result.error["code"] == "instruction.unknown"
    assert fake.calls == []


def test_unknown_instruction_is_reported_by_the_entry():
    """调用不存在的指令时入口返回 instruction.unknown"""
    result = routing.execute({"instruction": "NoSuchInstruction", "arguments": {}}, CONTEXT)
    assert result.status == "failed"
    assert result.error["code"] == "instruction.unknown"


@pytest.mark.parametrize("refusal", [
    "instruction_error",
    "permission_error",
])
def test_authorization_denial_stays_closed_without_retry(kernel, fake, monkeypatch, refusal):
    """权限端口拒绝时不执行 owner 且不可重试

    内核在执行前向权限端口提问；端口抛出 instruction.forbidden 或 PermissionError 时，调用以不可重试的 instruction.forbidden 失败，owner 不执行，幂等键不被占用，权限允许后用同一个键重试只执行一次。

    :importance: P1
    :design: decision_b820faf42218
    """
    from management_portal import permission_system
    from management_portal.hatg.contracts import InstructionError

    def refuse(*args, **kwargs):
        if refusal == "instruction_error":
            raise InstructionError("instruction.forbidden", "Denied")
        raise PermissionError("Denied")

    monkeypatch.setattr(kernel, "_authorize", None)
    monkeypatch.setattr(permission_system, "authorize_instruction", refuse)
    call = scheduler_call(idempotency_key="after-permission-granted")
    result = kernel.execute(call, CONTEXT)
    assert result.status == "failed"
    assert result.error["code"] == "instruction.forbidden"
    assert result.error["retryable"] is False
    assert result.error["commit_state"] == "not_committed"
    assert fake.calls == []

    monkeypatch.setattr(permission_system, "authorize_instruction", lambda *args, **kwargs: None)
    allowed = kernel.execute(call, CONTEXT)
    assert allowed.status == "committed"
    assert len(fake.calls) == 1


def test_routing_sends_each_call_to_its_owner(monkeypatch, kernel, fake):
    """ISA 路由把每个调用发给指令所属 owner 的内核，socket 模式下走远程调用"""
    monkeypatch.setattr(kernel_module, "_KERNELS", {OWNER: kernel})
    result = routing.execute(scheduler_call(), CONTEXT)
    assert result.status == "committed"
    assert fake.calls[0][0] == "UpdateProviderAccount"

    remote = []
    configure_runtime(isa_routing='socket')
    from management_portal.hatg import socket_rpc

    def call_remote(owner, call, context, **controls):
        remote.append((owner, call.instruction, context.caller))
        return kernel.execute(call, context, instruction_id=controls["instruction_id"])

    monkeypatch.setattr(socket_rpc, "call_remote", call_remote)
    routing.execute({"instruction": "GetLineage", "arguments": {"lineage_id": "lineage_aaaaaaaaaaaa"}}, CONTEXT)
    routing.execute({"instruction": "ResolveResource", "arguments": {"address": "knowledge_aaaaaaaaaaaa"}}, CONTEXT)
    assert remote == [("lineage", "GetLineage", "alice"), ("resource", "ResolveResource", "alice")]


def test_clear_mailbox_runs_where_its_target_mailbox_is_held(monkeypatch):
    """ClearMailbox 带 resident_id 在 SocietyService 执行，带 user_id 在 Web 执行，owner 不符的本地调用被拒绝"""
    from management_portal.hatg import socket_rpc
    from management_portal.hatg.declarations import InstructionDeclaration, P

    declaration = instruction_catalog()["ClearMailbox"]
    assert declaration.owners == ("web", "lineage")
    assert declaration.owner_for({"resident_id": "resident_aaaaaaaaaaaa"}) == "lineage"
    assert declaration.owner_for({"user_id": "alice", "mode": "all"}) == "web"
    assert declaration.schema()["argument_owners"] == [{"argument": "resident_id", "owner": "lineage"}]
    with pytest.raises(RuntimeError, match="未声明参数"):
        InstructionDeclaration(name="X", category="conversation", owner="web", description="d",
                               parameters=(P("a"),), argument_owners=(("b", "lineage"),))

    remote = []
    monkeypatch.setattr(kernel_module, "_KERNELS", {})
    configure_runtime(isa_routing='socket')
    monkeypatch.setattr(socket_rpc, "call_remote", lambda owner, call, context, **_: remote.append(owner) or "sent")
    assert routing.execute({"instruction": "ClearMailbox", "arguments": {"resident_id": "resident_aaaaaaaaaaaa"}}, CONTEXT) == "sent"
    assert routing.execute({"instruction": "ClearMailbox", "arguments": {"user_id": "alice", "mode": "all"}}, CONTEXT) == "sent"
    assert remote == ["lineage", "web"]
    refused = routing.execute_local(InstructionCall.from_payload(
        {"instruction": "ClearMailbox", "arguments": {"resident_id": "resident_aaaaaaaaaaaa"}}), CONTEXT, owner="web")
    assert refused.status == "failed" and "不由 web 执行" in refused.error["message"]

    from types import SimpleNamespace
    from management_portal.hatg.contracts import InstructionError
    from management_portal.society_service.isa import execution

    arguments = {"resident_id": "resident_aaaaaaaaaaaa", "mode": "all"}
    with pytest.raises(InstructionError, match="只用于清理 User Mailbox"):
        execution.clear_mailbox(SimpleNamespace(argument=arguments.get))


def test_self_description_is_answered_by_the_entry(monkeypatch):
    """ListInstructions 显式展开完整目录，GetInstructionSchema 由入口直接应答"""
    monkeypatch.setattr(kernel_module, "_KERNELS", {})
    configure_runtime(isa_routing='socket')
    listing = routing.execute({"instruction": "ListInstructions", "arguments": {"group": "all"}}, CONTEXT)
    assert listing.status == "committed"
    names = {item["instruction"] if "instruction" in item else item["name"] for item in listing.result["instructions"]}
    # The entry lists the whole catalog, whatever instructions it declares.
    assert names == set(instruction_catalog())
    schema = routing.execute({"instruction": "GetInstructionSchema", "arguments": {"instruction": "WatchTriggerPath"}}, CONTEXT)
    assert schema.status == "committed"
    assert schema.result["schema"]["streaming"] is True


def test_streaming_instructions_only_run_through_the_stream_entry(monkeypatch):
    """流式指令只能经流式入口调用，普通入口拒绝流式指令，流式入口拒绝普通指令"""
    batches = [[{"cursor": "1", "type": "invocation"}], [{"cursor": "2", "type": "run_finished"}]]
    names = [name for name, item in instruction_catalog().items() if "lineage" in item.owners]
    binding = OwnerBinding(
        owner="lineage",
        handlers={name: (lambda invocation: {}) for name in names if not instruction_catalog()[name].streaming},
        streams={name: (lambda invocation: iter(batches)) for name in names if instruction_catalog()[name].streaming},
    )
    lineage_kernel = InstructionKernel(binding, store=None, authorize=lambda *args: None)
    monkeypatch.setattr(kernel_module, "_KERNELS", {"lineage": lineage_kernel})
    call = {"instruction": "WatchTriggerPath", "arguments": {"lineage_id": "lineage_aaaaaaaaaaaa", "trigger_path_id": "run_aaaaaaaaaaaa"}}
    assert list(routing.stream(call, CONTEXT)) == batches
    direct = routing.execute(call, CONTEXT)
    assert direct.status == "failed"
    assert direct.error["code"] == "instruction.invalid_arguments"
    with pytest.raises(Exception):
        routing.stream({"instruction": "GetLineage", "arguments": {"lineage_id": "lineage_aaaaaaaaaaaa"}}, CONTEXT)


@pytest.mark.parametrize("code,status,expected", [
    ("authorization.version_conflict", 409, "instruction.version_conflict"),
    ("credentials_unavailable", 503, "instruction.failed"),
    ("authorization.invalid_principal", 400, "instruction.invalid_arguments"),
    ("authorization.denied", 403, "instruction.forbidden"),
    ("resource.missing", 404, "instruction.not_found"),
    ("resource.busy", 409, "instruction.conflict"),
    ("storage.broken", 500, "instruction.failed"),
])
def test_owner_error_codes_outside_the_vocabulary_are_mapped_and_kept_as_reason(code, status, expected):
    """owner 返回的非标准错误码映射到 ISA 错误码，原错误码保留在 reason"""
    from management_common.operation.errors import OperationError
    from management_portal.hatg.contracts import ERROR_STATUS, InstructionError, normalize_error

    for raised in (OperationError("owner failure", code=code, http_status=status),
                   InstructionError(code, "owner failure", http_status=status)):
        error = normalize_error(raised)
        assert error.code == expected and error.code in ERROR_STATUS
        assert error.details["reason"] == code
        assert error.http_status == ERROR_STATUS[expected]


def test_an_interrupted_execution_is_reported_unknown_not_rerun(kernel, fake):
    """执行中断的写指令重试时报告提交状态未知，不重新执行"""
    call = scheduler_call(idempotency_key="interrupted")
    first = kernel.execute(call, CONTEXT)
    assert first.status == "committed" and len(fake.calls) == 1
    # Simulate a process that died just after its business side effect.
    kernel.store.database.write(lambda connection: connection.execute(
        "UPDATE instruction_executions SET status='executing' WHERE instruction_id=%s",
        (first.instruction_id,),
    ))
    retried = kernel.execute(call, CONTEXT)
    assert len(fake.calls) == 1
    assert retried.status == "failed" and retried.replayed
    assert retried.error["commit_state"] == "unknown"
    assert retried.error["details"]["reason"] == "interrupted"
    again = kernel.execute(call, CONTEXT)
    assert again.error == retried.error and len(fake.calls) == 1


def test_a_transient_failure_does_not_occupy_the_idempotency_key(kernel, fake):
    """可重试且未提交的瞬时失败不占用幂等键：同键同内容重试会重新执行并成功"""
    fake.failures.append(InstructionError("lineage.busy", "Lineage 忙", retryable=True))
    call = scheduler_call(idempotency_key="transient")
    first = kernel.execute(call, CONTEXT)
    assert first.status == "failed" and first.error["retryable"] is True
    second = kernel.execute(call, CONTEXT)
    assert second.status == "committed" and not second.replayed
    assert len(fake.calls) == 2
    third = kernel.execute(call, CONTEXT)
    assert third.replayed and len(fake.calls) == 2


def test_a_terminal_failure_is_still_replayed_for_the_same_key(kernel, fake):
    """终态失败（参数错误等）仍作为该键的结果保存并重放"""
    fake.failures.append(InstructionError("instruction.invalid_arguments", "参数无效"))
    call = scheduler_call(idempotency_key="terminal")
    first = kernel.execute(call, CONTEXT)
    again = kernel.execute(call, CONTEXT)
    assert first.status == again.status == "failed" and again.replayed
    assert len(fake.calls) == 1


def test_a_handler_error_after_a_committed_domain_write_stays_projection_pending(kernel, fake):
    """领域已提交、投影失败后处理函数又抛错：回执是 projection_pending，由维护补投影，而不是普通失败"""
    from management_common.projection_receipts import project_committed

    def fail_after_commit():
        project_committed({"projection": "page"}, lambda: (_ for _ in ()).throw(RuntimeError("down")))
        raise RuntimeError("late failure")

    def handler(name):
        def run(invocation):
            fail_after_commit()
        return run

    binding = fake.binding()
    binding.handlers = {name: handler(name) for name in binding.handlers}
    pending = InstructionKernel(binding, store=kernel.store, authorize=lambda *args: None)
    result = pending.execute(scheduler_call(idempotency_key="after-commit"), CONTEXT)
    assert result.status == "failed"
    assert result.error["code"] == "instruction.projection_pending"
    assert result.error["commit_state"] == "committed"
    assert [item["instruction_id"] for item in kernel.store.pending_projections()] == [result.instruction_id]


def test_prune_continues_over_several_batches_and_frees_stale_recovery_holds(kernel, fake, monkeypatch):
    """防重记录清理：积压超过一批时继续清理；长期无人确认的恢复占用在 30 天后释放，旧栅栏过期"""
    from management_portal.hatg import store as store_module

    monkeypatch.setattr(store_module, "PRUNE_BATCH_SIZE", 2)
    for number in range(5):
        kernel.execute(scheduler_call(idempotency_key=f"old-{number}"), CONTEXT)
    kernel.store.database.write(lambda connection: connection.execute(
        "UPDATE instruction_executions SET updated_at=now() - interval '40 days', recovery_key='held'"
    ))
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    # The first sweep frees the holds nobody acknowledged; the records then expire in batches.
    kernel.store.prune(now=now)
    assert kernel.store.prune(now=now) == 5
    with kernel.store.database.read() as connection:
        assert connection.execute("SELECT count(*) FROM instruction_executions WHERE status='expired'").fetchone()[0] == 5


def test_pending_projection_read_uses_the_partial_index(kernel):
    """待补投影读取走部分索引，不按主键扫整张表；索引只建一次"""
    with kernel.store.database.read() as connection:
        assert connection.execute("SELECT to_regclass(current_schema() || '.instruction_executions_pending_idx')"
                                  ).fetchone()[0] is not None
        connection.execute("SET enable_seqscan = off")
        plan = "\n".join(row[0] for row in connection.execute(
            "EXPLAIN SELECT * FROM instruction_executions WHERE instruction_id > '' "
            "AND (error_json::jsonb ->> 'code') = 'instruction.projection_pending' "
            "ORDER BY instruction_id LIMIT 128").fetchall())
    assert "instruction_executions_pending_idx" in plan


def test_a_replay_returns_the_result_fields_the_declaration_marks(kernel):
    """声明里标 replay 的结果字段在执行记录中原样保留，重放时返回；未标注的非引用字段不保留"""
    from management_portal.hatg.declarations import InstructionDeclaration, R

    declaration = InstructionDeclaration(
        name="UpdateProviderAccount", category="execution", owner="execution", description="d", mutates=True,
        result=(R("modified_at", description="修改时间", replay=True), R("note", description="说明")),
    )
    assert declaration.replay_fields == ("modified_at",)
    call = scheduler_call(idempotency_key="replay-fields")
    kernel.store.begin(instruction_id="inst_exe_replay", call=call, declaration=declaration, caller="alice",
                       entry="web", scope=("caller", "alice"), now="2026-11-27T00:00:00.000Z")
    kernel.store.finish("inst_exe_replay", status="committed", now="2026-11-27T00:00:01.000Z",
                        result={"account_id": "acct_one", "modified_at": "2026-11-27T00:00:00Z", "note": "x" * 500},
                        declaration=declaration)
    saved = kernel.store.get("inst_exe_replay")["references"]
    assert saved == {"account_id": "acct_one", "modified_at": "2026-11-27T00:00:00Z"}


def test_advisory_lock_sessions_are_reused_and_release_their_lock(kernel):
    """advisory lock 复用空闲连接：释放后同一个键可再次取得，不在每次调用新开连接；失败后的连接被丢弃"""
    import time
    key = uuid.uuid4().int >> 65
    database = kernel.store.database
    def lock_pid():
        with database.read() as c:
            return c.execute("SELECT pid FROM pg_locks WHERE locktype='advisory' AND classid=%s AND objid=%s AND granted",
                             (key >> 32, key & 0xffffffff)).fetchone()[0]

    with database.advisory_lock(key, blocking=False) as first:
        assert first is True
        first_pid = lock_pid()
        with database.advisory_lock(key, blocking=False) as second:
            assert second is False  # held by the first session
    with database.advisory_lock(key, blocking=False) as again:
        assert again is True
        assert lock_pid() == first_pid
    with pytest.raises(RuntimeError):
        with database.advisory_lock(key, blocking=False):
            raise RuntimeError("handler failed")
    # A discarded PostgreSQL session releases locks when the server
    # observes EOF. Probe from a different session with a bounded deadline.
    deadline = time.monotonic() + 3
    while True:
        with database.advisory_lock(key, blocking=False) as after_failure:
            if after_failure:
                break
        assert time.monotonic() < deadline, "Discarded session retained its lock"
        time.sleep(.01)


def test_a_lost_connection_without_a_key_does_not_invite_a_retry():
    """无幂等键的变更指令在连接中断后结果未知，不标记可重试；带键的仍可重试，只读不受影响"""
    from management_portal.hatg.socket_rpc import _forbid_blind_retry

    def lost() -> InstructionError:
        return InstructionError("instruction.owner_unavailable", "断开", retryable=True, commit_state="unknown")

    unkeyed = lost()
    _forbid_blind_retry(scheduler_call(), unkeyed)
    assert unkeyed.retryable is False and "hint" in unkeyed.details
    keyed = lost()
    _forbid_blind_retry(scheduler_call(idempotency_key="k"), keyed)
    assert keyed.retryable is True
    read = lost()
    _forbid_blind_retry(InstructionCall.from_payload({"instruction": "ListProviders", "arguments": {}}), read)
    assert read.retryable is True


def test_instruction_entries_hide_tool_names_and_scripts_validate_their_arguments():
    """指令列表和 schema 隔离工具，Effect 静态分析使用同一能力声明。"""
    from management_portal.hatg.catalog import declaration
    from management_portal.society_service.lineage.program_diagnostics import effect_script_analysis

    operation = declaration("GetPulse", scope="tool")
    assert operation is declaration("GetPulse", scope="script")
    assert operation.tool == "pulse" and operation.surface == "tool"
    assert "GetPulse" not in {item["instruction"] for item in routing.instruction_page(group="all")[0]}
    for call in [InstructionCall("GetPulse"), InstructionCall("GetInstructionSchema", {"instruction": "GetPulse"})]:
        error = routing.execute(call, CONTEXT).error
        assert error["code"] == "instruction.unknown" and "builtin:pulse" in error["message"]
    assert not effect_script_analysis({"script": 'GetPulse user_id="alice"'}).diagnostics
    for script in ['GetPulse typo="alice"', "UnknownScriptCommand"]:
        assert effect_script_analysis({"script": script}).diagnostics


def test_tool_name_collision_fails_when_building_catalog(monkeypatch):
    """功能能力与指令重名时，目录在启动过程拒绝加载。"""
    from types import SimpleNamespace
    from management_portal.hatg import catalog
    from management_portal.tools.tool_contracts import ToolDeclaration

    operation = ToolDeclaration(name="GetLineage", tool="example", description="Conflict")
    installed = catalog.contributions
    monkeypatch.setattr(catalog, "contributions", lambda hook: (
        (("example", SimpleNamespace(DECLARATIONS=(operation,))),) if hook == "tools.declarations" else installed(hook)))
    with pytest.raises(RuntimeError, match="GetLineage"):
        catalog._catalog.__wrapped__()


def test_society_tool_runs_on_its_owner_through_signed_socket(monkeypatch, tmp_path):
    """Web 入口通过持有者套接字执行 Society 能力，授权使用原调用者。"""
    import json
    import socketserver
    import threading
    from types import SimpleNamespace
    from management_common.rpc_auth import RpcAuthenticator
    from management_common.service.endpoint import LocalServiceSocketMixin, service_endpoint
    from management_portal.features import registry as portal_features; from management_portal.resources import tool_gateway as tools
    from management_portal.resources.providers.tool import install_portal_tools, module_definitions
    from management_portal.hatg import catalog, socket_rpc, socket_server
    from management_portal.society_service import isa
    from management_portal.tools.tool_contracts import ToolDeclaration

    operation = ToolDeclaration(name="ReadExample", owner="lineage", tool="example", description="Read caller")
    implementations = SimpleNamespace(OWNER="lineage", HANDLERS={"ReadExample": lambda inv: {"caller": inv.caller}})
    from dataclasses import replace
    from management_common import feature_contributions
    provider = feature_contributions._provider()
    installed = provider.read

    def contributions(hook):
        extra = {"tools.declarations": SimpleNamespace(DECLARATIONS=(operation,)), "tools.handlers": implementations}
        return installed(hook) + ((("example", extra[hook]),) if hook in extra else ())

    monkeypatch.setattr(feature_contributions, "_installed", replace(provider, read=contributions))
    catalog.instruction_catalog.cache_clear()
    catalog._catalog.cache_clear()
    try:
        install_portal_tools(module_definitions())
        owner_kernel = InstructionKernel(isa.binding(), store=None, authorize=lambda *_: None)
        monkeypatch.setattr(routing, "kernel_for", lambda owner, required=False: owner_kernel if required else None)
        path = tmp_path / "society.sock"
        auth = RpcAuthenticator(path)
        visited = []
        resolutions = []

        def owner_socket(owner):
            assert owner == "lineage"
            resolutions.append(owner)
            return path

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                request = json.loads(self.rfile.readline())
                params = request["params"]
                caller = auth.authenticate(request["method"], params, request["auth"])
                visited.append((caller, params["scope"]))
                socket_server.serve(params, request["id"], self.reply, owner="lineage", verified_caller=caller)

            def reply(self, result):
                self.wfile.write(json.dumps(result).encode() + b"\n")

        class Server(LocalServiceSocketMixin, socketserver.TCPServer):
            pass

        endpoint = service_endpoint(path)
        Server.endpoint = endpoint
        Server.address_family = endpoint.family
        monkeypatch.setattr(socket_rpc, "owner_socket", owner_socket)
        with Server(endpoint.address, Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                receipt = tools.execute({"tool": "builtin:example", "operation": "ReadExample", "arguments": {}}, CONTEXT)
                assert receipt["status"] == "committed", receipt
                assert receipt["result"] == {"caller": CONTEXT.caller}
                assert receipt["call_id"].startswith("inst_lin_")
                result = routing.execute(InstructionCall("ReadExample"), CONTEXT, scope="script")
                assert result.raise_for_error() == {"caller": CONTEXT.caller}
                assert result.instruction_id.startswith("inst_lin_")
                assert len(resolutions) == len(visited) == 2
            finally:
                server.shutdown()
                thread.join()
        assert visited == [(CONTEXT.caller, "tool"), (CONTEXT.caller, "script")]
    finally:
        catalog.instruction_catalog.cache_clear()
        catalog._catalog.cache_clear()


def test_import_failure_before_domain_entry_can_retry_but_late_failure_is_unknown(kernel, fake, monkeypatch):
    from management_portal.hatg.kernel import OwnerBinding
    def fail_import(self, name):
        raise ImportError("missing during owner preparation")
    with monkeypatch.context() as patch:
        patch.setattr(OwnerBinding, "handler", fail_import)
        call = scheduler_call(idempotency_key="loading")
        failure = kernel.execute(call, CONTEXT)
        assert failure.error["commit_state"] == "not_committed"
        assert failure.error["retryable"]
    assert kernel.execute(call, CONTEXT).status == "committed"
    from management_common.postgres.commit_observation import external_effect_possible

    def fail_after_dispatch(invocation):
        external_effect_possible()
        raise ImportError("after external dispatch")

    monkeypatch.setitem(kernel.binding.handlers, "UpdateProviderAccount", fail_after_dispatch)
    failure = kernel.execute(scheduler_call(idempotency_key="late"), CONTEXT)
    assert failure.error["commit_state"] == "unknown"
