"""A lost submission receipt never grants ownership to cancel a guessed input.

:module: platform.core
"""
from __future__ import annotations

import json

import pytest
from management_portal.features.test_framework.storage import case_state, save_case

from management_portal.hatg.contracts import InstructionError
from management_portal.society_service.resident.handoff import ResidentInputTerminated
from management_portal.features.test_framework import runner_adapters, tau
from management_portal.features.test_framework.records import RunRecords
from management_portal.features.test_framework.runner_adapters import TauAdapter
from management_portal.features.test_framework.tau import TauConfig
from management_portal.features.test_framework.tau_campaign import TauCampaignExecutor
from tests.support.support_test_framework_test_support import _tau_config, _verified_dev_target


PENDING = {"resident_id": "resident-original", "lineage_id": "lineage-original",
           "request_id": "request-before-trigger", "message_id": "",
           "event_source_id": "event-source", "effect_id": "effect-original",
           "submission_state": "pending"}
ACCEPTED = {**PENDING, "message_id": "message-actually-accepted", "submission_state": "submitted",
            "trigger_path_id": "trigger-original", "event_id": "event-original"}
PLANNED = {"case_id": "test_123456789abc", "case_title": "Recover the original input",
           "description": "Do not resend or release its environment.", "module": "platform.core",
           "implementation": {"id": "impl-recovery", "task_prompt": "Observe the page."},
           "runner": {"id": "tau"}}
VERDICT = {**ACCEPTED, "message": 'PORTAL_TAU_RESULT: {"status":"reported","process":{"status":"completed"},"summary":"completed",'
           '"issues":[],"evidence":[]}'}


@pytest.fixture
def config(tmp_path, monkeypatch):
    storage = tmp_path / "state.json"
    storage.write_text("{}")
    storage.chmod(0o600)
    # These delivery tests use synthetic inputs. Cleanup-state reconciliation
    # is exercised separately below against the official ISA boundary.
    monkeypatch.setattr(tau, "executor_runtime_issue", lambda: "")
    monkeypatch.setattr(tau, "browser_runtime_issue", lambda: "")
    monkeypatch.setattr(runner_adapters, '_confirmed_terminal_input', lambda *_: True)
    return _tau_config(storage)


@pytest.mark.parametrize('state', ['queued', 'running', 'cancelling', 'completed', 'failed', 'cancelled'])
def test_cleanup_rechecks_original_input_after_explicit_requeue(tmp_path, monkeypatch, state):
    """旧终态检查点不能允许清理已正式放回队列的同一输入。"""
    from management_portal.hatg import isa_client
    resident_id, message_id = 'resident_0123456789ab', 'msg_original'
    save_case(tmp_path, checkpoint={
        'schema': 'tfi.tau-invocation-checkpoint', 'safe_to_cleanup': True,
        'handle': {'resident_id': resident_id, 'message_id': message_id},
    })
    def call(actor, instruction, arguments):
        assert actor == runner_adapters.TAU_ACTOR
        assert instruction == 'GetInputState'
        assert arguments == {'resident_id': resident_id, 'message_id': message_id}
        return {'input_state': {'message_id': message_id, 'state': state}}
    monkeypatch.setattr(isa_client, 'call', call)
    assert TauAdapter.cleanup_ready(run_dir=tmp_path) is (state in {'completed', 'failed', 'cancelled'})


def test_cleanup_retains_resources_if_current_input_cannot_be_read(tmp_path, monkeypatch):
    """正式终态读取失败时保留资源，不沿用旧的safe标志。"""
    from management_portal.hatg import isa_client
    save_case(tmp_path, checkpoint={
        'schema': 'tfi.tau-invocation-checkpoint', 'safe_to_cleanup': True,
        'handle': {'resident_id': 'resident_0123456789ab', 'message_id': 'msg_original'},
    })
    def unavailable(*args, **kwargs):
        raise InstructionError('instruction.owner_unavailable', 'temporary restart')
    monkeypatch.setattr(isa_client, 'call', unavailable)
    assert not TauAdapter.cleanup_ready(run_dir=tmp_path)


def execute(adapter, tmp_path, **options):
    return adapter.execute(run_id="testrun_0123456789abcdef", planned=options.pop("planned", PLANNED),
                           run_dir=tmp_path / "evidence", actor="requester",
                           emit=lambda _text: None, cancelled=options.pop("cancelled", lambda: False), **options)


def lost_receipt(**kwargs):
    kwargs["on_assigned"](PENDING)
    raise InstructionError("instruction.failed", "interrupted", commit_state="unknown",
                           details={"reason": "interrupted", "instruction_id": "inst_lin_original"})


def test_interrupted_receipt_resumes_actual_input_without_resubmission(tmp_path, config):
    """提交回执丢失时 TAU 解析出实际输入继续等待结果，不重新提交"""
    sent, resolved, resumed, persisted = [], [], [], []

    def invoke(**kwargs):
        sent.append(True)
        lost_receipt(**kwargs)

    def resolve(**kwargs):
        resolved.append(kwargs["handle"])
        return ACCEPTED

    def resume(**kwargs):
        resumed.append(kwargs["message_id"])
        return VERDICT

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(), resume=resume,
                         resolve_submission=resolve,
                         cancel_invocation=lambda *args: pytest.fail("accepted work must continue"))
    outcome = execute(adapter, tmp_path, on_submitted=persisted.append)
    assert outcome.status == "reported"
    assert sent == [True]
    assert len(resolved) == 1
    assert all(resolved[0][key] == value for key, value in PENDING.items())
    assert resolved[0]["instruction_id"] == "inst_lin_original"
    assert resumed == [ACCEPTED["message_id"]]
    assert persisted[0]["request_id"] == PENDING["request_id"]
    assert persisted[0]["message_id"] == ""
    assert persisted[-1]["message_id"] == ACCEPTED["message_id"]
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")


def test_unresolved_submission_preserves_helpers_and_checkpoint(tmp_path, config, monkeypatch):
    """提交状态未确认时保留浏览器辅助进程和检查点，清理被拒绝"""
    adapter = TauAdapter(config, lost_receipt, lambda _: _verified_dev_target(),
                         resolve_submission=lambda **_: {**PENDING, "reason": "no unique causal path yet"},
                         cancel_invocation=lambda *args: pytest.fail("request ID is not an input ID"))
    persisted = []
    outcome = execute(adapter, tmp_path, on_submitted=persisted.append)
    assert outcome.status == "pending"
    assert persisted[-1]["submission_state"] == "pending"
    monkeypatch.setattr(runner_adapters, "_terminate_artifact_helpers",
                        lambda _: pytest.fail("unresolved work still owns its browser"))
    with pytest.raises(RuntimeError, match="尚未确认终止"):
        adapter.cleanup(run_dir=tmp_path / "evidence", emit=lambda _: None)
    state = case_state(tmp_path / "evidence")["checkpoint"]
    assert state["handle"]["request_id"] == PENDING["request_id"]
    assert state["safe_to_cleanup"] is False


def test_restarted_pending_submission_cancels_only_after_actual_identity(tmp_path, config):
    """重启后取消待定提交时先解析出实际消息再取消，不重新发送"""
    resumed = []

    def resume(**kwargs):
        assert kwargs["cancellation_requested"]()
        resumed.append(kwargs["message_id"])
        raise ResidentInputTerminated({"state": "cancelled", "message_id": ACCEPTED["message_id"]})

    adapter = TauAdapter(config, lambda **_: pytest.fail("must never send again"),
                         lambda _: _verified_dev_target(), resume=resume,
                         resolve_submission=lambda **_: ACCEPTED,
                         cancel_invocation=lambda *args: {"state": "cancelled"})
    outcome = execute(adapter, tmp_path, planned={**PLANNED, "_resume_invocation": PENDING},
                      cancelled=lambda: True)
    assert outcome.status == "cancelled"
    assert resumed == [ACCEPTED["message_id"]]
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")


def test_cleanup_waits_for_actual_terminal_after_cancel_ack(tmp_path, config, monkeypatch):
    """取消请求被确认后，清理仍等到输入实际进入终态才允许"""
    cancelled, observed = [], []
    monkeypatch.setattr(runner_adapters.time, "sleep", lambda _: None)

    def invoke(**kwargs):
        kwargs["on_submitted"](ACCEPTED)
        raise ValueError("observer failed after acceptance")

    def cancel(resident, actor, message):
        cancelled.append((resident, actor, message))
        return {"state": "cancelling"}

    def read(**kwargs):
        assert not adapter.cleanup_ready(run_dir=tmp_path / "evidence")
        observed.append(kwargs["message_id"])
        return {"state": "running" if len(observed) == 1 else "cancelled"}

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(),
                         cancel_invocation=cancel, read_input_state=read)
    outcome = execute(adapter, tmp_path)
    assert outcome.status == "error"
    assert cancelled == [(ACCEPTED["resident_id"], "test-actor", ACCEPTED["message_id"])]
    assert observed == [ACCEPTED["message_id"]] * 2
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")


def test_failed_cancellation_is_not_cleanup_permission(tmp_path, config, monkeypatch):
    """取消调用失败时 TAU 结果保持待定，不允许清理"""
    def invoke(**kwargs):
        kwargs["on_submitted"](ACCEPTED)
        raise ValueError("observation unavailable")

    def cancel(*args):
        raise PermissionError("access revoked")

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(), cancel_invocation=cancel)
    outcome = execute(adapter, tmp_path)
    assert outcome.status == "pending"
    assert not adapter.cleanup_ready(run_dir=tmp_path / "evidence")
    assert outcome.details["conversation"]["message_id"] == ACCEPTED["message_id"]

    from management_portal.features.test_framework import cancellation_tasks as tasks
    from management_portal.hatg import isa_client
    from management_portal.society_service.resident import handoff
    from management_common.tasks import store as queue

    mid = ACCEPTED['message_id']
    with queue.database().read() as connection:
        row = connection.execute("SELECT payload,state FROM tasks WHERE kind=%s AND task_id=%s",
                                 (tasks.KIND, mid)).fetchone()
        assert row['payload']['resident_id'] == ACCEPTED['resident_id'] and row['state'] == 'queued'
    calls = []
    state = {'message_id': mid, 'state': 'running'}
    monkeypatch.setattr(isa_client, 'call', lambda *_: {'input_state': state})
    monkeypatch.setattr(handoff, 'cancel_resident_invocation', lambda *args: calls.append(args))
    with tasks.store.database().transaction() as connection:
        job = tasks.store.claim_one(connection, 'test-worker', tasks.KIND, mid,
                                    owner_service='Web', lease_seconds=30)
    assert tasks.run(mid, job['payload']) > 0
    assert calls == [(ACCEPTED['resident_id'], runner_adapters.TAU_ACTOR, mid)]
    state['state'] = 'cancelled'
    assert tasks.run(mid, job['payload']) is None
    with tasks.store.database().transaction() as connection:
        assert tasks.store.finish(connection, job)
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")
    monkeypatch.setattr(runner_adapters, '_confirmed_terminal_input', lambda *_: False)
    assert not adapter.cleanup_ready(run_dir=tmp_path / "evidence")


def test_cancellation_expiry_keeps_first_failure_reason():
    from management_portal.features.test_framework import cancellation_tasks as tasks

    mid = ACCEPTED['message_id']
    tasks.enqueue('run', PLANNED['case_id'], ACCEPTED['resident_id'], mid)
    with tasks.store.database().transaction() as connection:
        connection.execute("UPDATE tasks SET deadline_at=now() WHERE kind=%s AND task_id=%s", (tasks.KIND, mid))
        job = tasks.store.claim_one(connection, 'expiry', tasks.KIND, mid, owner_service='Web',
                                    expired=True, lease_seconds=30)
        tasks.expired(mid, job['payload'], 'deadline')
        assert tasks.store.finish(connection, job, error='deadline')
        assert not tasks.store.finish(connection, job, error='duplicate')
        row = tasks.store.read_task(connection, tasks.KIND, mid)
    assert (row['state'], row['last_error']) == ('failed', tasks.store.DEADLINE_REASON + '\ndeadline')


@pytest.mark.parametrize("kind", ["ordinary", "delivery_rejected", "incomplete_rejection"])
def test_proven_unaccepted_request_ends_without_send_or_cancel(tmp_path, config, kind):
    """普通未受理保持不支持，明确未提交的交付失败保留错误与子回执，缺证继续观察"""
    rejection = {**PENDING, "submission_state": "not_submitted", "instruction_id": "inst_lin_original"}
    if kind != "ordinary":
        rejection.update(
            submission_failure_kind="delivery_rejected",
            submission_failure_instruction_id="inst_lin_child",
            submission_failure_code="instruction.forbidden",
            submission_failure_commit_state="not_committed" if kind == "delivery_rejected" else "unknown",
            submission_reason="Workspace binding missing",
        )
    adapter = TauAdapter(config, lost_receipt, lambda _: _verified_dev_target(),
                         resolve_submission=lambda **_: rejection,
                         cancel_invocation=lambda *args: pytest.fail("no input was accepted"))
    outcome = execute(adapter, tmp_path)
    assert outcome.status == {"ordinary": "unsupported", "delivery_rejected": "error",
                              "incomplete_rejection": "pending"}[kind]
    assert outcome.details["input_submitted"] is False
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence") is (kind != "incomplete_rejection")
    if kind == "delivery_rejected":
        proof = outcome.details["conversation"]
        assert proof == rejection
        assert proof["instruction_id"] == "inst_lin_original"
        assert proof["submission_failure_instruction_id"] == "inst_lin_child"
        assert proof["submission_failure_code"] == "instruction.forbidden"
        assert proof["submission_failure_commit_state"] == "not_committed"
        assert not proof.get("message_id")
        state = case_state(tmp_path / "evidence")["checkpoint"]
        assert state["handle"] == rejection and state["safe_to_cleanup"]


@pytest.mark.parametrize("scenario", ["unknown", "accepted", "wrong_request", "busy", "snapshot_drift", "proven"])
def test_settle_one_rejected_workflow_delivery(tmp_path, monkeypatch, scenario):
    """The authenticated Run owner records a single proven rejection without dispatch or cleanup."""
    from management_portal.society_service.resident import handoff as resident_handoff
    from management_portal.features.test_framework import slots, web
    from management_portal.features.test_framework.service import TestFrameworkService

    service = TestFrameworkService(state_root=tmp_path, launch=lambda _: pytest.fail("no launch"))
    monkeypatch.setattr(web.test_framework_api, "service", lambda: service)
    records = service.records
    group_id = "module:platform.core"
    other_id = "module:workflow.knowledge"
    next_case = {**PLANNED, "case_id": "test_23456789abcd"}
    plan = {"campaign": "tau", "selected": [PLANNED, next_case], "execution": {"groups": [
        {"group_id": group_id, "module_id": "platform.core", "runner": "tau", "item_indexes": [0, 1]},
        {"group_id": other_id, "module_id": "workflow.knowledge", "runner": "tau", "item_indexes": []},
    ]}}
    run_id = records.create(plan, "requester")["run_id"]
    handle = {**PENDING, "case_id": PLANNED["case_id"], "instruction": "TriggerEvent",
              "event_id": "event-original", "trigger_path_id": "trigger-original",
              "idempotency_key": "workflow:original"}
    records.update(run_id, {"status": "running", "started_at": "original", "error": "original run error"})
    records.update_group(run_id, group_id, {"status": "running", "error": "original observation error",
                         "current_case_id": PLANNED["case_id"], "case_started_at_epoch": 123,
                         "active_invocation": handle})
    records.update_group(run_id, other_id, {"status": "running", "active_invocation": {"request_id": "other"}})
    directory = tmp_path / "run-artifacts" / run_id / "module-platform.core" / PLANNED["case_id"]
    directory.mkdir(parents=True)
    snap = {**handle, "effect_id": "wrong"} if scenario == "snapshot_drift" else handle
    save_case(directory, checkpoint={"safe_to_cleanup": False, "handle": snap})
    seen = []

    def resolve(*, actor, handle):
        assert actor == runner_adapters.TAU_ACTOR
        seen.append(handle)
        if scenario == "unknown":
            return handle
        if scenario == "accepted":
            return {**handle, **ACCEPTED}
        return {**handle, "instruction_id": "inst_parent", "submission_state": "not_submitted",
                "submission_failure_kind": "delivery_rejected", "submission_failure_instruction_id": "inst_child",
                "submission_failure_commit_state": "not_committed", "submission_failure_code": "instruction.forbidden",
                "submission_reason": "workspace is not bound"}

    monkeypatch.setattr(resident_handoff, "resolve_invocation_submission", resolve)
    payload = {"run_id": run_id, "group_id": group_id, "case_id": PLANNED["case_id"],
               "request_id": "wrong" if scenario == "wrong_request" else handle["request_id"]}
    http = web.TestLabHttp(respond=lambda _, code, body: (code, body), read_json=lambda _: payload,
                           exception_response=lambda _, exc: pytest.fail(str(exc)),
                           serve_bytes=None, unavailable_response=None)
    before = records.get(run_id)
    from management_portal import permission_system
    monkeypatch.setattr(permission_system, "allows",
                        lambda user, name, args: user == "requester" and name == "CancelTestRun"
                        and args == {"run_id": run_id})
    assert http.settle_tau_delivery(None, None, "another-actor")[0] == 403
    if scenario == "busy":
        with slots.exclusive("tau-module:platform.core", stop=lambda: True) as acquired:
            assert acquired
            assert http.settle_tau_delivery(None, None, "requester")[0] == 400
        assert not seen
    elif scenario != "proven":
        assert http.settle_tau_delivery(None, None, "requester")[0] == 400
    else:
        code, receipt = http.settle_tau_delivery(None, None, "requester")
        assert code == 200 and receipt["request_id"] == handle["request_id"]
        assert http.settle_tau_delivery(None, None, "requester") == (200, receipt)
        assert seen == [handle]
        after = records.get(run_id)
        group = after["groups"][0]
        assert (group["status"], group["active_invocation"]) == ("error", {})
        assert group["error"] == before["groups"][0]["error"]
        assert group["case_started_at_epoch"] == 123 and group["delivery_settlement"] == receipt
        assert after["groups"][1] == before["groups"][1]
        assert after["started_at"] == before["started_at"] and after["error"] == before["error"]
        assert after["results"] == group["results"] and len(after["results"]) == 1
        result = after["results"][0]
        assert (result["case_id"], result["status"]) == (PLANNED["case_id"], "error")
        assert result["details"]["input_submitted"] is False
        assert result["details"]["process"]["status"] == "not_started"
        # An executor that selected this group before settlement must not
        # overwrite its terminal state or start the next planned case.
        executor = TauCampaignExecutor(records, tmp_path / "run-artifacts", object())
        assert executor._execute_group_with_slot(run_id, plan["execution"]["groups"][0],
                                                 plan["selected"], directory, "requester") == (
            "error", "original observation error",
        )
        assert records.get(run_id)["results"] == after["results"]
    assert case_state(directory)["checkpoint"]["handle"] == snap
    assert not case_state(directory)["checkpoint"]["safe_to_cleanup"]
    if scenario != "proven":
        assert records.get(run_id) == before


@pytest.mark.parametrize("scenario", ["malformed_report", "cancelled_before_input"])
def test_campaign_finishes_malformed_report_and_reports_unstarted_cancellation(tmp_path, config, monkeypatch, scenario):
    monkeypatch.setattr(TauCampaignExecutor, "_verify_source", lambda _self, _item: None)
    plan = {"executable": True, "campaign": "tau", "selected": [PLANNED], "execution": {"groups": [{
        "group_id": "module:platform.core", "module_id": "platform.core", "runner": "tau",
        "item_indexes": [0], "continue_on_failure": True}]}}
    records = RunRecords(tmp_path)
    run_id = records.create(plan, "requester")["run_id"]

    def invoke(**kwargs):
        kwargs["on_submitted"](ACCEPTED)
        return {**ACCEPTED, "message": 'PORTAL_TAU_RESULT: {"process":{"status":[]}}'}

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target())
    monkeypatch.setattr(adapter, "cleanup", lambda **_: {"complete": True})
    monkeypatch.setattr(adapter, "finalize_group", lambda **_: {"status": "complete"})
    if scenario == "cancelled_before_input":
        monkeypatch.setattr(runner_adapters._TauCaseRun, "_prepare_assignment", lambda _: runner_adapters.AdapterResult(
            status="cancelled", details={"summary": "配置等待已取消，未发送用例"}))
    status = TauCampaignExecutor(records, tmp_path / "artifacts", adapter).run(run_id)
    record = records.get(run_id)
    assert status == ("error" if scenario == "malformed_report" else "cancelled")
    assert record["finished_at"]
    assert record["groups"][0]["active_invocation"] == {}
    report = record["results"][0]["details"]
    assert report["process"]["status"] == ("blocked" if scenario == "malformed_report" else "not_started")
    if scenario == "malformed_report":
        assert report["issues"][0]["category"] == "tool"


def test_pre_submission_lifecycle_rejection_does_not_create_unknown_input(tmp_path, config, monkeypatch):
    """投递前资源归属检查拒绝时不发送输入，也不进入未知回执循环"""
    from management_common.resource.lifecycle import LifecycleStore

    def reject(_self, _scope, _actor):
        raise ValueError("Resident still belongs to an unfinished resource lifecycle")

    monkeypatch.setattr(LifecycleStore, "bind", reject)

    def invoke(**kwargs):
        kwargs["on_assigned"](PENDING)
        pytest.fail("submission must stop before the instruction is sent")

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(),
                         resolve_submission=lambda **_: pytest.fail("no submission to resolve"),
                         cancel_invocation=lambda *args: pytest.fail("no input to cancel"))
    persisted = []
    outcome = execute(adapter, tmp_path, on_submitted=persisted.append)
    assert outcome.status == "unsupported"
    assert "unfinished resource lifecycle" in outcome.details["summary"]
    assert persisted == []
    checkpoint = case_state(tmp_path / "evidence")["checkpoint"]
    assert checkpoint["handle"]["submission_state"] == "not_submitted"
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")


@pytest.mark.parametrize("crash", [False, True])
def test_campaign_preserves_unresolved_work_and_recovers_without_retrigger(tmp_path, config, monkeypatch, crash):
    """提交结果未知或执行器崩溃时 TAU 运行保持进行中，下次执行观察原请求而不重发"""
    monkeypatch.setattr(TauCampaignExecutor, "_verify_source", lambda _self, _item: None)
    plan = {"schema": "tfi.test-run-plan", "executable": True, "campaign": "tau",
            "selected": [PLANNED], "execution": {"mode": "parallel-modules", "groups": [{
                "group_id": "module:platform.core", "module_id": "platform.core", "runner": "tau",
                "item_indexes": [0], "continue_on_failure": True}]}}
    records = RunRecords(tmp_path)
    run_id = records.create(plan, "requester")["run_id"]
    sent, cleaned, finalized = [], [], []

    def invoke(**kwargs):
        sent.append(True)
        kwargs["on_assigned"](PENDING)
        if crash:
            raise SystemExit("executor disappeared after acceptance")
        raise InstructionError("instruction.failed", "interrupted", commit_state="unknown")

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(),
                         resolve_submission=lambda **_: PENDING, resume=lambda **_: VERDICT)
    monkeypatch.setattr(adapter, "cleanup", lambda **_: cleaned.append(True))
    monkeypatch.setattr(adapter, "finalize_group", lambda **_: finalized.append(True) or {"status": "complete"})
    executor = TauCampaignExecutor(records, tmp_path / "artifacts", adapter)
    if crash:
        with pytest.raises(SystemExit):
            executor.run(run_id)
    else:
        assert executor.run(run_id) == "running", records.get(run_id).get("error")
    record = records.get(run_id)
    assert record["status"] == "running"
    assert not record.get("finished_at")
    assert not record["results"]
    assert record["groups"][0]["active_invocation"]["request_id"] == PENDING["request_id"]
    assert not cleaned and not finalized
    # The next executor observes the durable request, even if the plan source changed.
    monkeypatch.setattr(TauCampaignExecutor, "_verify_source", lambda _self, _: pytest.fail("do not prepare new work"))
    adapter.resolve_submission = lambda **_: ACCEPTED
    records.update(run_id, {"executor": {**record["executor"], "pid": 999_999_999}})
    assert executor.run(run_id) == "reported"
    assert sent == [True]
    assert cleaned == [True] and finalized == [True]
    assert records.get(run_id)["groups"][0]["active_invocation"] == {}


@pytest.mark.parametrize("rejected", [False, True, "delivery_rejected"])
def test_owner_exception_preserves_late_causal_locator(tmp_path, config, rejected):
    """业务方异常带回的新定位信息保留，明确的 Effect 交付拒绝记录为错误"""
    from management_portal.society_service.workflow.lineage_workflows import WorkflowFailed, WorkflowPending

    late = {**PENDING, "instruction_id": "inst_lin_after_assignment", "event_id": "event-late"}
    if rejected == "delivery_rejected":
        late.update(submission_state="not_submitted", submission_failure_kind="delivery_rejected",
                    submission_failure_instruction_id="inst_lin_child",
                    submission_failure_code="instruction.forbidden",
                    submission_failure_commit_state="not_committed",
                    submission_reason="Workspace binding missing")
    persisted, observations = [], []

    def invoke(**kwargs):
        kwargs["on_assigned"](PENDING)
        error_type = WorkflowFailed if rejected else WorkflowPending
        raise error_type(late, {})

    def resolve(**kwargs):
        observations.append(kwargs["handle"])
        assert kwargs["handle"]["instruction_id"] == late["instruction_id"]
        return ACCEPTED

    adapter = TauAdapter(config, invoke, lambda _: _verified_dev_target(),
                         resolve_submission=resolve, resume=lambda **_: VERDICT,
                         cancel_invocation=lambda *args: pytest.fail("no unrelated cancellation"))
    outcome = execute(adapter, tmp_path, on_submitted=persisted.append)
    assert outcome.status == {False: "reported", True: "unsupported", "delivery_rejected": "error"}[rejected]
    if rejected == "delivery_rejected":
        assert outcome.details["conversation"]["submission_failure_instruction_id"] == "inst_lin_child"
    assert any(handle.get("instruction_id") == late["instruction_id"] for handle in persisted)
    assert bool(observations) is not rejected
    assert adapter.cleanup_ready(run_dir=tmp_path / "evidence")


def test_campaign_process_exit_recovers_through_real_invocation_resolver(tmp_path, config, monkeypatch):
    """TriggerEvent 受理后执行器退出，恢复时经触发路径找到实际消息且只触发一次"""
    from management_portal.hatg import isa_client; from management_portal.society_service.resident import handoff as resident_handoff

    binding = {key: PENDING[key] for key in ("resident_id", "lineage_id", "event_source_id", "effect_id")}
    instruction_id, path_id, actual_id = "inst_lin_original_accepted", "path-original", ACCEPTED["message_id"]
    path = {"trigger_path_id": path_id, "lineage_id": binding["lineage_id"], "root_kind": "event",
            "root_node_id": binding["event_source_id"], "occurrence_id": "event-original",
            "cause_kind": "instruction", "cause_id": instruction_id}
    calls, prepared, cleaned = [], [], []
    original_key = None

    def call(actor, name, arguments=None, **options):
        nonlocal original_key
        assert actor == "test-actor"
        calls.append(name)
        if name == "TriggerEvent":
            assert original_key is None, "a recovered request must never trigger twice"
            original_key = options["key"]
            raise SystemExit("process exits after acceptance, before any receipt")
        if name == "GetInstructionExecution":
            if "instruction_id" in arguments:
                assert arguments["instruction_id"] == instruction_id
            else:
                assert arguments["instruction"] == "TriggerEvent"
                assert arguments["idempotency_key"] == original_key
            return {"instruction_id": instruction_id, "instruction": "TriggerEvent", "status": "failed",
                    "references": {}, "error": {"commit_state": "unknown", "code": "instruction.failed"}}
        if name == "ListTriggerPaths":
            return {"paths": [path]}
        if name == "GetTriggerPath":
            assert arguments["trigger_path_id"] == path_id
            return {"path": path, "steps": {"items": [
                {"step_id": "effect-step", "kind": "effect", "node_id": binding["effect_id"]},
                {"step_id": "resident-step", "kind": "resident", "node_id": binding["resident_id"],
                 "input_message_id": actual_id}], "next_offset": None},
                "edges": {"items": [{"source_step_id": "effect-step", "target_step_id": "resident-step"}],
                          "next_offset": None}}
        if name == "GetInputState":
            assert arguments["message_id"] == actual_id
            return {"input_state": {"message_id": actual_id, "state": "completed"}}
        pytest.fail(f"unexpected instruction: {name}")

    def resume(**kwargs):
        assert kwargs["message_id"] == actual_id
        return VERDICT

    monkeypatch.setattr(isa_client, "call", call)
    monkeypatch.setattr(resident_handoff, "ensure_invocation_resident", lambda **_: binding)
    monkeypatch.setattr(resident_handoff, "resume_and_wait", resume)
    monkeypatch.setattr(TauCampaignExecutor, "_verify_source", lambda _self, _item: None)
    adapter = TauAdapter(config,
        lambda **kwargs: resident_handoff.run_resident_turn(**kwargs, workflow_binding=binding, resident_binding=binding),
        lambda _: _verified_dev_target(), resume=resume)
    monkeypatch.setattr(adapter, "cleanup", lambda **_: cleaned.append(True))
    monkeypatch.setattr(adapter, "finalize_group", lambda **_: {"status": "complete"})
    plan = {"schema": "tfi.test-run-plan", "executable": True, "campaign": "tau",
            "selected": [PLANNED], "execution": {"mode": "parallel-modules", "groups": [{
                "group_id": "module:platform.core", "module_id": "platform.core", "runner": "tau",
                "item_indexes": [0], "continue_on_failure": True}]}}
    records = RunRecords(tmp_path)
    run_id = records.create(plan, "requester")["run_id"]
    executor = TauCampaignExecutor(records, tmp_path / "artifacts", adapter)
    with pytest.raises(SystemExit):
        executor.run(run_id)
    record = records.get(run_id)
    original = record["groups"][0]["active_invocation"]
    assert original["submission_state"] == "pending" and not original.get("message_id")
    assert original["request_id"] and original["idempotency_key"] == original_key
    assert not cleaned and record["status"] == "running"
    records.update(run_id, {"executor": {**record["executor"], "pid": 999_999_999}})
    assert executor.run(run_id) == "reported", records.get(run_id).get("error")
    assert calls.count("TriggerEvent") == 1 and calls.count("GetInstructionExecution") >= 1
    assert cleaned == [True]
    assert not records.get(run_id)["groups"][0]["active_invocation"]
