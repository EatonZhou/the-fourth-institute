"""Low weekly quota is reviewed before delivery, and steward safety needs no model.

:module: lineage.hatg
"""
from __future__ import annotations

from management_portal.society_service import relay_domain
from tests.support.family_test_support import set_test_members
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401 - fixture dependencies
from tests.support.team_workflow_test_support import team  # noqa: F401 - fixture dependencies

from tests.support.family_quota_test_support import _account, quota_family
from types import SimpleNamespace

import pytest

from management_portal.society_service.family import facade as family_facade, role_intake as family_quota; from management_portal.society_service.resident import account_policy as accounts_policy, backend as resident_backend, conversation_stream as resident_conversation_stream, domain as resident_domain, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, restart_domain as resident_restart_domain, record_domain as resident_record_domain; from management_portal.society_service.lineage import human_notifications as lineage_human_notifications
from management_portal.society_service.domain_ports import execution_port
from tests.support.cross_owner_storage_test_support import ACTOR
from tests.support.resident_mailbox_requeue_test_support import _record
from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain


def test_family_switching_stays_among_subscriptions_unless_a_kind_is_allowed():
    """Family 自动切换只在订阅账号之间进行

    服务账号和 API 只有在用户列入 auto_migrate_priority，或与原账号同种类时才会被自动选中。

    :design: decision_a64b3ea2c3c5
    """
    api = {**_account("api", 90), "kind": "api_profile", "billing_account_id": "openai"}
    service = _account("svc", 95, provider="kimi", kind="service")
    pick = lambda accounts, **kwargs: accounts_policy.fallback_account(
        accounts, "codex", "one", [], **kwargs).get("account_id", "")
    assert pick([_account("one", 5), api, service]) == ""
    assert pick([_account("one", 5), api, service, _account("two", 40, provider="claude")]) == ""
    assert pick([_account("one", 5), api, service], priority=[{"kind": "codex:api_profile:openai", "model": "default"}]) == "codex_api"
    assert pick([_account("one", 5), api, service], priority=[{"kind": "kimi:service", "model": "default"}]) == "kimi_svc"
    # General automatic selection uses the same billing and Provider boundary.
    assert accounts_policy.fallback_account([_account("one", 5), api], "codex", "one", []) == {}
    # The source's own non-subscription kind stays allowed.
    source = {**_account("one", 5), "kind": "api_profile", "billing_account_id": "openai"}
    assert pick([source, api]) == "codex_api"


def test_emergency_target_when_all_same_model_peers_are_depleted_stale_or_busy():
    """换号使用配置兼容性、空位及已尝试账号记录。"""
    candidates = [_account("one", 4), _account("two", 0), _account("three", 50, fresh=False),
                  _account("four", 45), _account("claude_one", 80, provider="claude")]
    # The only peer with usable quota has no free slots.
    candidates[3].update(max_concurrency=1, active_count=1)
    pick = lambda tried: accounts_policy.fallback_account(
        candidates, "codex", "one", tried, priority=[{"kind": "claude:subscription_login", "model": "default"}])["account_id"]
    assert pick([]) == "claude_claude_one"
    assert pick(["codex_three"]) == "claude_claude_one"
    assert pick(["codex_three", "codex_two"]) == "claude_claude_one"


@pytest.fixture
def switching_family(quota_family, monkeypatch):
    """Explicit Resident policy and authoritative Scheduler gate for migration."""
    f = quota_family
    record = _record(f.steward)
    record['execution_settings'] = {**record.get('execution_settings', {}),
        'account_selection': 'auto', 'auto_switch_on_quota': True, 'model': 'default'}
    resident_record_domain.save_resident_record(record, commit_configuration=True)
    f.gate = {'state': 'closed', 'reason': 'quota_used_up', 'account_id': 'codex_one'}
    f.accounts[0]['quota_reserve'].update(used_up=True, automatic_paused=True)
    monkeypatch.setattr(execution_port, 'service', lambda: SimpleNamespace(
        accounts=lambda: {'accounts': f.accounts},
        binding_quota_states=lambda bindings: {binding: dict(f.gate) for binding in bindings}))
    return f


@pytest.mark.parametrize("gate", [{"state": "unknown", "reason": "quota_unknown"},
                                  {"state": "closed", "reason": "quota_used_up"}])
def test_open_role_availability_ignores_historical_quota_incidents(monkeypatch, gate):
    from management_portal.society_service.resident import work_recovery as resident_work_recovery

    monkeypatch.setattr(resident_record_domain, "resident_intake_state", lambda _: "open")
    monkeypatch.setattr(resident_work_recovery, "latest_failed_input", lambda _: {})
    record = {"backend_route_id": "one"}
    assert family_quota.role_availability(record, execution_gate=gate)["status"] == "available"


def test_low_weekly_request_relays_original_content_once(quota_family):
    """Family 周额度预防与监督

    :design: decision_44cf587c1721
    """
    f = quota_family
    repo = resident_conversation_stream.get_repository()
    result = relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)
    assert resident_execution_work.read(_record(f.steward)) == {}
    assert result["status"] == "relayed"
    original = repo.message(f.facade, f.message)
    delivered = repo.message(f.member, result["message_id"])
    assert delivered["content_parts"] == original["content_parts"]
    assert delivered["author_id"] == ACTOR
    assert repo.input_state(f.facade, f.message)["state"] == "completed"
    assert relay_domain.relay_message(f.facade, f.message, f.member, ACTOR) == result
    assert resident_execution_work.read(_record(f.steward)) == {}


@pytest.mark.parametrize("weekly,short", [(5, 90), (70, 6)])
def test_member_with_available_windows_does_not_require_review(quota_family, weekly, short):
    """Family 周额度预防与监督

    :design: decision_44cf587c1721
    """
    f = quota_family
    f.accounts[0] = _account("one", weekly, short=short)
    assert relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)["status"] == "relayed"
    assert resident_execution_work.read(_record(f.steward)) == {}


def _text_of(message):
    return "".join(part.get("text", "") for part in message["content_parts"])


@pytest.mark.parametrize("typed_question", [False, True])
def test_answer_and_organization_requests_can_reach_own_steward(quota_family, typed_question):
    """owner 引用 steward 经门面发出的消息回复时，回复直接交给 steward

    Steward 经门面发出的普通消息或问题卡片收到引用回答时，quoted_member 与转交授权指向 Steward；原回答及作者完整保留，问题卡片在门面校验，经过验证的原样转交才能在 Steward 处接受；错误单成员选择在尚无副本被接受时允许向 Steward 重试；Steward 处理后改派业务成员，保留原任务文本、作者和转交关联，原问题回答标记留在门面；不做额度复核，没有对应引用或合法转交关联的输入不能使用该问题卡片。

    decision_15f7df737ed5: the steward asks the owner through the facade, and the owner's quoting answer reaches it."""
    from management_portal.society_service import outward_messages
    from management_common.async_questions import question_answer_id, question_message_parts
    from management_portal.society_service.resident.questions import prepare_question_answer
    from tests.support.isa_test_support import run

    f = quota_family
    repo = resident_conversation_stream.get_repository()
    asked = "msg_00000000000005a1"
    repo.append_message(f.facade, {
        "message_id": asked, "role": "agent", "author_id": f.facade, "created_at": "2026-10-13T01:00:00Z",
        "content_parts": question_message_parts("以哪一份记录为准？", [{"question_index": 0, "title": "以哪一份记录为准？"}], f.facade, asked)
                         if typed_question else [{"type": "text", "text": "两位成员对接口版本的记录矛盾，以哪一份为准？"}],
        "recipients": [{"kind": "user", "id": ACTOR}],
        "origin": outward_messages.message_origin(f.facade, initiated_by=f.steward),
    }, activated_at="2026-10-13T01:00:00Z")
    request = {"content_parts": [{"type": "text", "text": "以 B 的记录为准"}], "quote": {"message_id": asked}}
    if typed_question:
        request["message_id"] = question_answer_id(f.facade, asked)
        request["content_parts"].append({"type": "async_question_answer", "source_message_id": asked,
                                         "answers": [{"question_index": 0, "answer": "以 B 的记录为准"}]})
    answer = run("DeliverMessage", {"resident_id": f.facade, "message": request},
        actor=ACTOR, key="answer-steward").raise_for_error()["message_id"]
    facade = _record(f.facade)
    assert family_facade.quoted_member(facade, repo.message(f.facade, answer)) == f.steward
    assert family_facade.relay_delegates((f.facade, answer), f.steward)
    monkeypatch = pytest.MonkeyPatch()
    try:
        # The waiting label follows the same explicit quote as routing,
        # including a Family with just one business member.
        monkeypatch.setattr(family_facade, "family_members", lambda _: [f.member])
        waiting = family_facade.project_messages(facade, [repo.message(f.facade, answer)],
                                                input_states={answer: "queued"})
        assert waiting[0]["relay"]["resident_id"] == f.steward
    finally:
        monkeypatch.undo()
    # Organization work can reach the own Steward without pretending to answer it.
    assert not family_facade.answers_steward(facade, repo.message(f.facade, f.message))
    assert family_facade.relay_delegates((f.facade, f.message), f.steward)
    if typed_question:
        # Access to the facade alone does not let an unrelated delivery use
        # its question set: only the validated unchanged Family relay can.
        with pytest.raises(ValueError, match="问题不存在"):
            prepare_question_answer(f.steward, repo.message(f.facade, answer), repo)
        # The answer is queued on the facade; the referenced question does
        # not authorize a different member to accept it.
        f.accounts[0] = _account("one", 70)
        with pytest.raises(ValueError, match="问题不存在或已不可用"):
            relay_domain.relay_message(f.facade, answer, f.member, ACTOR)
        assert repo.message(f.member, answer) is None
        assert answer not in family_facade.relay_links(facade)
        assert repo.input_state(f.facade, answer)['state'] == 'queued'
    with pytest.raises(ValueError, match="不在门面转交成员中"):
        relay_domain.relay_message(f.facade, f.message, "resident_ffffffffffff", ACTOR)

    # The steward's own week is low (4%), but it keeps its own reserve and is not asked to review itself.
    done = relay_domain.relay_message(f.facade, answer, f.steward, ACTOR)
    assert done["status"] == "relayed" and done["member_id"] == f.steward
    delivered = repo.message(f.steward, done["message_id"])
    assert _text_of(delivered).endswith("以 B 的记录为准") and delivered["author_id"] == ACTOR
    assert delivered["content_parts"] == repo.message(f.facade, answer)["content_parts"]
    projected = family_facade.project_messages(facade, [repo.message(f.facade, answer)],
                                               input_states={answer: "completed"})
    assert projected[0]["relay"]["resident_id"] == f.steward
    if typed_question:
        from management_portal.society_service.family import reassign as family_reassign

        # Once the Steward has handled the answer, its task can pass to a
        # business member without pretending that member owns the question.
        original_parts = list(repo.message(f.facade, answer)["content_parts"])
        repo.set_input_state(f.steward, done["message_id"], "completed")
        moved = family_reassign.reassign_request(f.facade, answer, f.member, ACTOR, reason="目标已确认，继续设计方案")
        copy = repo.message(f.member, moved["message_id"])
        assert copy["content_parts"] == [original_parts[0]]
        assert copy["author_id"] == ACTOR
        assert repo.message(f.facade, answer)["content_parts"] == original_parts
        assert family_facade.relay_links(facade)[answer]["resident_id"] == f.member


def test_completed_relay_does_not_request_replay_of_failed_router(quota_family, monkeypatch):
    from management_portal.society_service.family import recovery
    from management_portal.society_service.resident import work_recovery

    f = quota_family
    repo = resident_conversation_stream.get_repository()
    target = relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)["message_id"]
    router = {**_record(f.spare), "family": {"role": "router", "family_id": "fbi_test"}}
    mid = "msg_" + "a" * 32
    monkeypatch.setattr(recovery, "_route_source", lambda *args: (_record(f.facade), f.message))
    assert not recovery.routed_request_completed(router, mid, {})
    repo.set_input_state(f.member, target, "completed")
    assert recovery.routed_request_completed(router, mid, {})
    monkeypatch.setattr(family_facade, "is_operating_role", lambda record: True)
    monkeypatch.setattr("management_portal.society_service.family.owners.recovery_recipients",
                        lambda *args: pytest.fail("already delivered"))
    work_recovery._notify_steward_blocked(router, mid, "timeout")


def test_recovery_notification_follows_exact_input_and_preserves_receipt(quota_family):
    f = quota_family
    repo = resident_conversation_stream.get_repository()
    lid = _record(f.steward)["lineage_id"]
    mid = "msg_" + "b" * 32
    key = f"work-recovery:{f.steward}:{mid}"
    failed = repo.set_input_state(f.steward, mid, "failed")
    repo.set_input_state(f.member, mid, "completed")
    original = lineage_human_notifications.create_notification(
        lid, title="需恢复", message="请手动恢复", severity="error", recipients=[ACTOR],
        notification_id=key, created_by="portal")["notification"]

    def read():
        return next(item for group in lineage_human_notifications.list_actor_notifications(ACTOR, [lid])
                    for item in group["notifications"] if item["id"] == key)

    assert read() == original
    assert repo.inputs.resolve_verified_delivery(f.steward, mid, failed["updated_at"], f.spare, "review")
    resolved = read()
    assert resolved["severity"] == "success" and "无需手动恢复" in resolved["message"]
    assert resolved["created_at"] == original["created_at"]
    stored = next(n for group in lineage_human_notifications.get_lineage_data_store().human_notification_records([lid])
                  for n in group["runtime"]["notifications"] if n["id"] == key)
    assert stored == original


def test_blocked_steward_recovery_notifies_only_the_failed_inputs_human(quota_family, monkeypatch):
    """steward 恢复受阻仅通知失败输入的人类发起者

    :module: platform.core"""
    from management_common.principal.principal_core import message_origin
    from management_portal.society_service.resident import work_recovery as resident_work_recovery

    f = quota_family
    message_id = "msg_000000000000000000000000000005a2"
    resident_conversation_stream.get_repository().append_message(f.steward, {
        "message_id": message_id, "role": "user", "author_id": f.facade,
        "origin": message_origin(f.facade, initiated_by="requesting-user"),
        "created_at": "2026-10-13T01:00:00Z", "content_parts": [{"type": "text", "text": "Review"}],
    }, activated_at="2026-10-13T01:00:00Z")
    notices = []
    monkeypatch.setattr(lineage_human_notifications, "create_notification", lambda *args, **kwargs: notices.append(kwargs))
    resident_work_recovery._notify_steward_blocked(_record(f.steward), message_id, "No backend")
    assert len(notices) == 1
    assert notices[0]["recipients"]
    assert notices[0]["notification_id"].endswith(message_id)


def test_facade_does_not_grant_quota_release_to_steward(switching_family, monkeypatch):
    """门面历史放行不会扩散到 steward

    :design: decision_a64b3ea2c3c5
    """
    f = switching_family
    f.accounts[:] = [_account("one", 0), _account("two", 0)]
    for account in f.accounts:
        account['quota_reserve'].update(used_up=True, automatic_paused=True)
    resident_input_queue_domain.commit_resident_intake_state(_record(f.steward), "open")
    monkeypatch.setattr(resident_restart_domain, "restart_resident_session", lambda *args, **kwargs: pytest.fail("no safe target"))
    monkeypatch.setattr(lineage_human_notifications, "create_notification", lambda *args, **kwargs: None)
    family_quota.reserve_candidate(_record(f.steward))

    facade = _record(f.facade)
    facade["quota_reserve_override"] = {"binding_id": resident_backend.execution_binding_id(facade), "enabled": True, "revision": 3}
    resident_record_domain.save_resident_record(facade, commit_configuration=True)
    family_quota.reserve_candidate(_record(f.steward))
    assert not (_record(f.steward).get("quota_reserve_override") or {}).get("enabled")


@pytest.mark.parametrize("remaining,short,fresh,expected", [
    (80, 9, True, 9), (10, 80, True, 10), (0, 80, False, None),
])
def test_observed_reserve_uses_fresh_limiting_window(remaining, short, fresh, expected):
    """执行前迁移使用新鲜的最短额度窗口。"""
    assert accounts_policy.reserve_remaining(_account("one", remaining, short=short, fresh=fresh)) == expected


def test_invalid_and_stale_observations_are_not_exhaustion():
    """未知与非法窗口不当成零，明确耗尽的计费账号仍触发。"""
    for value in (None, float("nan"), float("inf"), True, -1, 101):
        account = _account("one", 50)
        for window in account["quota_reserve"]["windows"]:
            window["remaining_percent"] = value
        assert accounts_policy.reserve_remaining(account) is None
    assert accounts_policy.reserve_remaining({"quota_reserve": {"fresh": True, "remaining": 0}}) == 0
    assert accounts_policy.reserve_remaining({"quota_reserve": {"fresh": False, "remaining": 0}}) is None


@pytest.mark.parametrize("weekly", [4, 70])
def test_selected_member_effect_keeps_admission_and_original_request(quota_family, weekly):
    """Router 选择成员后仍保留配额准入和原请求内容

    :module: platform.core"""
    from management_portal.society_service.family import definition as family_definition; from management_portal.society_service.lineage import effect_script as lineage_effect_script
    from tests.support.isa_test_support import ok

    f = quota_family
    f.accounts[0] = _account("one", weekly)
    resident_input_queue_domain.commit_resident_intake_state(_record(f.member), "open")
    calls = []

    def execute(call):
        calls.append(call.instruction)
        result = ok(call.instruction, call.arguments, actor=ACTOR)
        return lineage_effect_script.CallResult(True, result)

    inputs = {"arguments": {"members": [f.member], "steward": f.steward, "threshold": 60},
              "event": {"id": "event_1234567890abcdef",
                        "payload": {"input_business_ref": f"family-route/{f.facade}/message/{f.message}"}},
              "packet": {"message": {"data": {"target": f.member, "confidence": 100, "scope": "in"}}}}
    script = lineage_effect_script.parse(family_definition.FAMILY_ROUTE_RELAY_SCRIPT)
    outcome = lineage_effect_script.Interpreter(script, inputs, execute).run()
    replay = lineage_effect_script.Interpreter(script, inputs, execute).run()
    assert outcome.status == replay.status == "succeeded", (outcome.error, replay.error)
    assert replay.outputs == outcome.outputs
    repo = resident_conversation_stream.get_repository()
    original = repo.message(f.facade, f.message)
    links = family_facade.relay_links(_record(f.facade))
    assert calls == ["CheckRelayTarget", "RelayRequest"] * 2
    link = links[f.message]
    delivered = repo.message(f.member, link["message_id"])
    assert delivered["author_id"] == original["author_id"] == ACTOR
    assert delivered["content_parts"] == original["content_parts"]
    assert repo.input_state(f.member, link["message_id"])["state"] in {"queued", "running"}


def test_organization_request_reaches_steward_once_without_business_quota_review(quota_family):
    """本 Steward 接组织原文，不需要引用或把自己加入业务名册。"""
    f = quota_family
    repo = resident_conversation_stream.get_repository()
    original = repo.message(f.facade, f.message)
    done = relay_domain.relay_message(f.facade, f.message, f.steward, ACTOR)
    assert done["status"] == "relayed"
    assert relay_domain.relay_message(f.facade, f.message, f.steward, ACTOR) == done
    delivered = repo.message(f.steward, done["message_id"])
    assert delivered["content_parts"] == original["content_parts"]
    assert delivered["author_id"] == original["author_id"]


def _relay_call(call):
    """Execute the relay Effect's ordinary public instruction."""
    from tests.support.isa_test_support import ok

    assert call.instruction == "KeepFacadeNotice"
    return ok(call.instruction, call.arguments, actor=ACTOR)


def test_a_result_report_stays_at_the_facade_without_member_input_or_quota_review(quota_family):
    """门面收下结果报告：额度不足的成员也不收到输入，不生成额度复核，门面摘要可读到它"""
    from management_portal.society_service.family import definition as family_definition; from management_portal.society_service.lineage import effect_script as lineage_effect_script
    from tests.support.isa_test_support import ok, run

    f = quota_family
    repo = resident_conversation_stream.get_repository()
    calls = []

    def execute(call):
        calls.append(dict(call.arguments))
        return lineage_effect_script.CallResult(True, _relay_call(call))

    inputs = {"arguments": {"members": [f.member], "steward": f.steward, "threshold": 60},
              "event": {"payload": {"input_business_ref": f"family-route/{f.facade}/message/{f.message}"}},
              "packet": {"message": {"text": "修复完成报告，无需成员行动", "data": {"disposition": "notice"}}}}
    script = lineage_effect_script.parse(family_definition.FAMILY_ROUTE_RELAY_SCRIPT)
    outcome = lineage_effect_script.Interpreter(script, inputs, execute).run()
    replay = lineage_effect_script.Interpreter(script, inputs, execute).run()

    assert outcome.status == replay.status == "succeeded"
    assert outcome.outputs == replay.outputs and outcome.outputs["state"] == "kept"
    assert all(call["message_id"] == f.message for call in calls)
    assert repo.input_state(f.facade, f.message)["state"] == "completed"
    # The member (4% weekly) got nothing, and nobody asked the steward about quota.
    assert resident_execution_work.read(_record(f.member)) == {}
    assert resident_execution_work.read(_record(f.steward)) == {}
    assert f.message not in family_facade.relay_links(_record(f.facade))
    # A kept notice is not relayed afterwards either.
    refused = run("RelayRequest", {"resident_id": f.facade, "message_id": f.message, "member_id": f.member}, actor=ACTOR)
    assert refused.status == "failed" and "排队请求" in refused.error["message"]
    # The steward's facade summary reads it, so members can find it.
    inputs = ok("GetFacadeSummaryInputs", {"resident_id": f.facade}, actor=f.steward)
    assert [notice["message_id"] for notice in inputs["notices"]] == [f.message]
    assert inputs["notices"][0]["text"] == "持续检查权限并修复所有缺陷"
    assert "notices" in inputs["source_versions"]


def test_a_notice_names_no_member_and_a_relay_still_needs_one(quota_family):
    """告知不能同时指定成员或复核参数；普通转交仍必须选成员"""
    from tests.support.isa_test_support import run

    f = quota_family
    for arguments in ({"notice": True, "member_id": f.member}, {"notice": True, "reassign": True}, {}):
        result = run("RelayRequest", {"resident_id": f.facade, "message_id": f.message, **arguments}, actor=ACTOR)
        assert result.error["code"] == "instruction.invalid_arguments", result
    assert resident_conversation_stream.get_repository().input_state(f.facade, f.message)["state"] == "queued"


@pytest.mark.parametrize("resident_kind", ["steward", "spare"])
def test_automatic_api_without_balance_resumes_original_input(quota_family, monkeypatch, resident_kind):
    """An API permitted by admission must also pass the pre-continuation check."""
    from management_portal.society_service.resident import execution_domain as resident_execution_domain
    from tests.support.account_selection_test_support import api_account

    f = quota_family
    resident_id = getattr(f, resident_kind)
    record = _record(resident_id)
    settings = {**record["execution_settings"], "account_selection": "auto"}
    record["execution_settings"] = settings
    resident_record_domain.save_resident_record(record, commit_configuration=True)
    resident_input_queue_domain.commit_resident_intake_state(record, "open")
    f.accounts[:] = [api_account(record["backend_route_id"])]
    # Binding is covered by the account-selection tests; no native session or
    # model request is needed to exercise durable continuation admission.
    monkeypatch.setattr(resident_execution_domain, "bind_before_execution", lambda *_: None)
    resident_domain.deliver_resident_message_content(resident_id, ACTOR, "Continue the original request",
                                                   message_id="msg_0123456789abcdef0123456789abcdef")
    original = resident_execution_work.read(_record(resident_id))
    assert original["execution_id"] and not original.get("submitted_at")
    with resident_record_domain.state_lock(resident_id):
        prepared = resident_execution_domain._prepare_resident_continuation(_record(resident_id))
    assert prepared is not None
    current = resident_execution_work.read(_record(resident_id))
    assert current["continuation_id"] == prepared[1]
    assert current["execution_id"] == original["execution_id"]
    assert current["user_message_id"] == original["user_message_id"]
    assert current["raw_message"] == original["raw_message"]
    assert f.accounts[0]["quota_reserve"]["remaining"] is None


@pytest.mark.parametrize("change,blocked", [
    ({"enabled": False}, True), ({"status": "unavailable"}, False),
    ({"quota_reserve": {"status": "reserved"}}, False),
    ({"quota_reserve": {"used_up": True}}, False),
    ({"quota_reserve": {"automatic_paused": True}}, False),
    ({"quota_reserve": {"remaining": 0}}, False),
    ({"quota_reserve": {"close_threshold": {"metric": "balance", "value": 5}}}, False),
])
def test_automatic_api_reserve_check_keeps_real_account_restrictions(change, blocked):
    from tests.support.account_selection_test_support import api_account
    from management_portal.execution.accounts.selection import candidates

    row = api_account("one")
    for key, value in change.items():
        if key == "quota_reserve":
            row[key].update(value)
        else:
            row[key] = value
    # The policy consumed by Family owns candidate eligibility. Monitoring
    # percentages do not authorize a Family migration without its gate.
    from management_portal.execution.accounts.selection import available
    assert (not available(row)) is blocked
    assert (not candidates([row], row, model='model', effort='high')) is blocked
