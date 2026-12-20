"""Facade continue restores the original input and keeps its projection identity.

:module: lineage.hatg
:importance: P1
:design: decision_44cf587c1721
"""

from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401 - fixture dependencies
from tests.support.resident_delivery_test_support import delivery_resident  # noqa: F401 - fixture dependencies
from tests.support.family_recovery_test_support import _record, _send
from datetime import datetime, timedelta, timezone

import pytest

from management_portal.society_service.family import facade as family_facade, recovery as family_recovery; from management_portal.society_service.lineage import message_events as lineage_message_events; from management_portal.society_service.resident import access as resident_access, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from management_portal.society_service.lineage import failure_notifications as lineage_failure_notifications
from tests.support.isa_test_support import run
from tests.support.family_reassign_test_support import family
from tests.support.resident_mailbox_requeue_test_support import _round
from tests.support.family_test_support import set_role
from tests.support.lineage_lifecycle_test_support import lineage, graph, resident  # noqa: F401






def _view(family, message_id):
    facade = _record(family)
    return family_recovery.view(facade, family_recovery.records(facade)[message_id])


def _prepared_inputs(work):
    # Closed intake retains the next input as a dispatchable preparation head;
    # it belongs to the same waiting work as the rest of its queue.
    return [item for item in [work, *resident_execution_work.normalized_queue(work)]
            if item.get("user_message_id")]


def _failed_relay(family, monkeypatch):
    import copy
    from types import SimpleNamespace
    from management_portal.execution import execution_inputs
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.agent_data.data_projection import AgentDataProjector
    from management_portal.execution.contracts import ExecutionRequest
    from management_portal.execution.session.manager import RuntimeSession
    from management_portal.society_service.domain_ports import execution_port

    root = _send(family, "保留真实转交封装和原始正文")
    facade_id, member_id = family["facade"], family["wrong"]
    monkeypatch.setattr(family_facade, "validate_relay", lambda *_: (facade_id, root))
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": []}))
    result = run("RelayRequest", {
        "resident_id": facade_id, "message_id": root, "member_id": member_id,
    }, actor="sample_admin").raise_for_error()
    member_message = result["message_id"]
    record, repository = _find_resident(member_id), resident_conversation_stream.get_repository()
    work = resident_execution_work.read(record)
    candidates = [work, *resident_execution_work.normalized_queue(work)]
    queued = next(item for item in candidates if item.get("user_message_id") == member_message)
    original = copy.deepcopy(queued["input_message"])
    repository.validate_message_identity(member_id, original)
    request = ExecutionRequest.new(actor=queued["actor"], agent_id=member_id, provider="codex",
        service_type="agent_session", operation="turn", prompt="保留真实转交封装和原始正文",
        metadata={"user_message_id": member_message})
    job = copy.deepcopy(queued)
    job.update(execution_id=request.execution_id, queue=[item for item in work.get("queue", [])
                                                       if item["user_message_id"] != member_message])
    resident_execution_work.write(record, job)
    store = get_agent_data_store()
    now = datetime.now(timezone.utc).isoformat()
    store.begin_execution(execution_id=job["execution_id"], agent_id=member_id,
                          actor_ref=job["actor"], provider="codex", started_at=now)
    execution_inputs.attach(store, job["execution_id"], [{"message_id": member_message,
                            "role": "primary", "accepted_at": now}])
    resident_execution_work.retain_input_checkpoint(record, job, [])
    repository.commit_user_message(member_id, {**original, "activated_at": now})
    projector = AgentDataProjector(store)
    projector.begin(request, RuntimeSession(mode="stateless", binding_id="", backend_session_id="relay-recovery",
                                           is_new_backend_session=False), created_at=now)
    effective_prompt = "<resident-runtime-identity>test</resident-runtime-identity>\n" + request.prompt
    projector.observe_invocation(request.execution_id, SimpleNamespace(request=request, user_prompt=effective_prompt))
    trace = store.read_sequence(store.trace_sequence_id(member_id), limit=50)["segments"]
    assert any(segment["content"] == effective_prompt for segment in trace
               if segment["metadata"].get("kind") == "effective_provider_input")
    current = repository.validate_message_identity(member_id, original)
    assert current["content_parts"] == original["content_parts"]
    repository.set_input_state(member_id, member_message, "running")
    store.finish_execution(job["execution_id"], status="failed", finished_at=now)
    repository.set_input_state(member_id, member_message, "failed", error={"message": "provider timeout"})

    resident_execution_work.clear(record)
    return root, member_message, original


@pytest.mark.parametrize("automatic", [False, True])
def test_reassignment_prevents_requeue_of_failed_previous_holder(family, monkeypatch, automatic):
    from management_portal.society_service.resident.mailbox import DisplacedInput
    """改派后，手动和后台恢复都不能把旧副本重新放回队列。"""
    from management_portal.society_service.resident import input_recovery
    from management_portal.society_service import outward_messages

    root, old, _ = _failed_relay(family, monkeypatch)
    previous, target = family["wrong"], family["right"]
    move = {"resident_id": family["facade"], "message_id": root, "member_id": target}
    if not automatic:
        def interrupt(*args, **kwargs):
            raise RuntimeError("interrupted before replacement intake")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(outward_messages, "deliver_to_resident", interrupt)
            failure = run("ReassignRequest", move, actor="sample_admin")
            assert failure.error["details"]["reason"] == "family.reassignment_pending"
        with pytest.raises(DisplacedInput):
            input_recovery.requeue(previous, "sample_admin", old)
    moved = run("ReassignRequest", move, actor="sample_admin").raise_for_error()
    if automatic:
        from management_portal.execution.providers import egress
        from management_portal.society_service.resident import input_queue_domain, work_recovery

        with pytest.raises(DisplacedInput):
            input_recovery.requeue(previous, previous, old, portal_reason="session_restart_recovery", automatic=True)
        input_queue_domain.commit_resident_intake_state(_find_resident(previous), "open")
        repository = resident_conversation_stream.get_repository()
        repository.set_input_state(previous, old, "failed", error={"code": "network", "message": "connection error"})
        monkeypatch.setattr(egress, "provider_network_state", lambda *_: "allowed")
        assert work_recovery.run_recovery("", {"key": [previous, old]}) is None
        assert not work_recovery.recovery_entry(_find_resident(previous), old).get("attempts")
    else:
        result = run("RequeueMessage", {"resident_id": previous, "message_id": old}, actor="sample_admin")
        assert result.status == "failed" and result.error["code"] == "instruction.conflict"
    repository = resident_conversation_stream.get_repository()
    assert repository.input_state(previous, old)["state"] == "failed"
    assert not _prepared_inputs(resident_execution_work.read(_find_resident(previous)))
    assert repository.input_state(target, moved["message_id"])["state"] == "queued"
    recent = input_recovery.view(previous, "sample_admin")["recent"]
    assert not next(row for row in recent if row["message_id"] == old)["can_requeue"]


def test_continue_preserves_the_actual_relayed_input_after_execution(family, monkeypatch):
    """真实转交的接收封装进入 Conversation 后，失败恢复保留同一输入。"""
    _, member_message, original = _failed_relay(family, monkeypatch)
    member_id = family["wrong"]
    record, repository = _find_resident(member_id), resident_conversation_stream.get_repository()
    current = repository.validate_message_identity(member_id, original)
    command = _send(family, "continue")

    assert _view(family, command)["status"] == "queued", _view(family, command)
    assert repository.input_state(member_id, member_message)["state"] == "queued"
    assert repository.message(member_id, member_message)["content_parts"] == current["content_parts"]
    restored = resident_execution_work.read(record)
    assert [item["user_message_id"] for item in _prepared_inputs(restored)] == [member_message]
    assert _prepared_inputs(restored)[0]["input_message"] == original
    _send(family, "continue")
    assert [item["user_message_id"] for item in _prepared_inputs(
        resident_execution_work.read(record))] == [member_message]


def test_continue_requeues_failed_member_once_and_keeps_original_link(family):
    """Family continue 恢复原成员输入并保留投影关联"""
    repository = resident_conversation_stream.get_repository()
    root = _send(family, "完成双芯片方案，保留原始要求")
    member_message, _ = _round(family["wrong"], state="failed", text="完成双芯片方案，保留原始要求")
    family_facade.complete_relay((family["facade"], root), family["wrong"], member_message)
    before = family_facade.relay_links(_record(family))[root]
    shown = family_facade.project_messages(_record(family), repository.read_messages(family['facade']), input_states={})
    relay = next(message for message in shown if message['message_id'] == root)['relay']
    assert relay['state'] == 'failed'
    assert relay['error'] == repository.input_state(family['wrong'], member_message)['error']
    command = _send(family, "continue")
    assert repository.input_state(family["wrong"], member_message)["state"] == "queued"
    assert _view(family, command)["original_message_id"] == root
    assert _view(family, command)["resident_id"] == family["wrong"]
    assert family_facade.relay_links(_record(family))[root] == before
    # Retrying the same delivery and sending another continue do not add work.
    family_recovery.handle(_record(family), command)
    second = _send(family, "continue")
    work = resident_execution_work.read(_find_resident(family["wrong"]))
    assert [item["user_message_id"] for item in _prepared_inputs(work)] == [member_message]
    assert _view(family, second)["original_message_id"] == root
    assert _view(family, second)["status"] == "queued"
    assert repository.input_state(family["facade"], command)["state"] == "completed"
    assert command not in family_facade.relay_links(_record(family))


@pytest.mark.parametrize("control,selected,visible", [
    ("mute", "wrong", False),
    ("mute", "right", True),
    ("solo", "wrong", True),
    ("solo", "right", False),
])
def test_recovery_history_opens_with_personal_chat_controls(family, control, selected, visible):
    """A recovered request uses the same relay projection as ordinary history."""
    from management_portal.society_service.family import chat_preferences as family_chat_preferences; from management_portal.society_service.resident import protocol as resident_protocol

    root = _send(family, "恢复后的历史遵守Solo视图与Mute隐藏，原始输入不变")
    member_message, _ = _round(family["wrong"], state="failed", text="原请求")
    family_facade.complete_relay((family["facade"], root), family["wrong"], member_message)
    command = _send(family, "continue")
    facade = _record(family)
    family_chat_preferences.change(family["facade"], "sample_admin", family[selected], control, True)

    snapshot = resident_protocol.get_resident_conversation_snapshot(family["facade"], "sample_admin")

    shown_ids = {message["message_id"] for message in snapshot["messages"]}
    assert (root in shown_ids) is visible
    assert (command in shown_ids) is visible
    assert _view(family, command)["via"] == [
        {"resident_id": family["facade"], "title": facade["title"]},
    ]
    # The viewer's preference never changes the retained original input.
    repository = resident_conversation_stream.get_repository()
    assert repository.message(family["facade"], command)
    assert family_facade.relay_links(facade)[root]["message_id"] == member_message


def test_failed_routing_uses_original_payload_and_new_deduplicated_occurrence(family, monkeypatch):
    """Family 路由重试保留原请求并使用独立去重标识"""
    monkeypatch.setattr(family_facade, "has_relay_targets", lambda _record: bool(family["members"] or family["steward"]))
    root = _send(family, "请处理原始任务而不是 continue")
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    original = lineage_message_events.arrival_details(repository, family["facade"], root, family["steward"], facade)
    first_event = lineage_message_events.arrival_event("source", family["facade"], original)
    family_recovery.routing_failed(first_event.to_dict(), "Router 额度不足")
    assert repository.input_state(family["facade"], root)["state"] == "failed"
    for states in (None, {root: 'failed'}):
        shown = family_facade.project_messages(facade, repository.read_messages(family['facade']), input_states=states)
        relay = next(message for message in shown if message['message_id'] == root)['relay']
        assert relay['state'] == 'failed'
        assert 'Router 额度不足' in str(relay['error'])
    command = _send(family, "continue")
    details = lineage_message_events.arrival_details(repository, family["facade"], command, family["steward"], facade)
    assert details["message_id"] == root and details["author_id"] == "sample_admin"
    retry_event = lineage_message_events.arrival_event("source", family["facade"], details)
    assert retry_event.id != first_event.id
    assert retry_event.payload["message_id"] == first_event.payload["message_id"]
    assert lineage_message_events.arrival_details(repository, family["facade"], root, family["steward"], facade) is None
    assert _view(family, command)["status"] == "routing"
    duplicate = _send(family, "continue")
    assert lineage_message_events.arrival_details(repository, family["facade"], duplicate, family["steward"], facade) is None
    assert lineage_message_events.arrival_event("source", family["facade"], details).id == retry_event.id
    # An old failure cannot cancel the retry now underway.
    family_recovery.routing_failed(first_event.to_dict(), "旧失败")
    assert repository.input_state(family["facade"], root)["state"] == "queued"
    member_message, _ = _round(family["wrong"], state="failed", text="原始任务")
    family_facade.complete_relay((family["facade"], root), family["wrong"], member_message)
    assert repository.input_state(family["facade"], command)["state"] == "completed"
    projected = family_facade.project_messages(facade, repository.read_messages(family["facade"]), input_states={})
    shown = next(item for item in projected if item.get("message_id") == command)
    assert shown["relay"]["original_message_id"] == root
    assert shown["relay"]["resident_id"] == family["wrong"]


def test_own_steward_can_resume_a_quoted_failed_route_without_replacing_the_request(family):
    """Steward 的定向恢复沿原消息重试，保留作者、正文和幂等路由。"""
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    set_role(family["steward"], family_id=facade["family"]["family_id"], role="steward")
    root = _send(family, "三平台适配的完整原请求")
    before = repository.message(family["facade"], root)
    repository.set_input_state(family["facade"], root, "failed", error={"message": "指令未分类"})

    command = _send(family, "continue", quote=root, actor=family["steward"])
    assert repository.input_state(family["facade"], root)["state"] == "queued"
    assert repository.message(family["facade"], root) == before
    assert _view(family, command)["original_message_id"] == root
    assert _view(family, command)["status"] == "routing"
    assert family_recovery.arrival(_record(family), command) == root
    assert family_recovery.arrival(_record(family), root) is None
    family_recovery.handle(_record(family), command)
    assert _view(family, command)["status"] == "routing"


@pytest.mark.parametrize("relayed", [False, True])
def test_quoted_continue_does_not_revive_a_withdrawn_request(family, relayed):
    """撤回原请求或成员副本后，Steward 定向 continue 只能观察取消结果。"""
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    set_role(family["steward"], family_id=facade["family"]["family_id"], role="steward")
    root = _send(family, "已撤回的原始任务")
    if relayed:
        target = family["wrong"]
        target_message, _ = _round(target, state="cancelled", text="已撤回的原始任务")
        family_facade.complete_relay((family["facade"], root), target, target_message)
    else:
        target, target_message = family["facade"], root
        repository.set_input_state(target, target_message, "cancelled")
    before = repository.message(family["facade"], root)

    command = _send(family, "continue", quote=root, actor=family["steward"])
    family_recovery.handle(_record(family), command)

    assert repository.input_state(target, target_message)["state"] == "cancelled"
    assert repository.message(family["facade"], root) == before
    assert repository.input_state(family["facade"], command)["state"] == "completed"
    assert _view(family, command)["status"] == "cancelled"
    assert family_recovery.arrival(_record(family), command) is None


@pytest.mark.parametrize("cancel_before_intent", [False, True])
def test_saved_retry_intent_does_not_route_a_withdrawn_original(family, monkeypatch, cancel_before_intent):
    """恢复意图中断后，原请求取消优先于持久意图，重放不派发路由。"""
    from management_portal.society_service.state_store import get_lineage_data_store

    root = _send(family, "恢复途中撤回的原请求")
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    if cancel_before_intent:
        repository.set_input_state(family["facade"], root, "cancelled")
    else:
        repository.set_input_state(family["facade"], root, "failed")
    with monkeypatch.context() as interrupted:
        interrupted.setattr(family_recovery, "handle", lambda *_a: True)
        command = _send(family, "continue", quote=root)
    with get_lineage_data_store().family_relays.transaction(facade["lineage_id"], family["facade"]) as state:
        state["recoveries"][command].update(
            status="routing", route_occurrence=command, request_message_id=root,
            requested_at=repository.input_state(family["facade"], command)["updated_at"],
        )
    if not cancel_before_intent:
        repository.reopen_input(family["facade"], root)
        repository.set_input_state(family["facade"], root, "cancelled")

    assert repository.input_state(family["facade"], root)["state"] == "cancelled"
    assert family_recovery.arrival(facade, command) is None
    family_recovery.handle(facade, command)
    assert repository.input_state(family["facade"], root)["state"] == "cancelled"
    assert repository.input_state(family["facade"], command)["state"] == "completed"
    assert _view(family, command)["status"] == "cancelled"


@pytest.mark.parametrize("text,quoted", [("continue", False), ("内部进度汇报", True)])
def test_steward_messages_are_admitted_without_reopening_an_unselected_request(family, text, quoted):
    facade = _record(family)
    set_role(family["steward"], family_id=facade["family"]["family_id"], role="steward")
    root = _send(family, "原业务请求")
    repository = resident_conversation_stream.get_repository()
    repository.set_input_state(family["facade"], root, "failed")
    result = run("DeliverMessage", {"resident_id": family["facade"], "message": {
        "content_parts": [{"type": "text", "text": text}],
        **({"quote": {"message_id": root}} if quoted else {}),
    }}, actor=family["steward"])
    accepted = result.raise_for_error()
    assert repository.message(family["facade"], accepted["message_id"])["author_id"] == family["steward"]
    assert repository.input_state(family["facade"], root)["state"] == "failed"


def test_ambiguous_failures_require_a_quote_and_retry_failure_is_visible(family):
    """Family 多个失败请求要求引用选择并显示恢复失败"""
    repository = resident_conversation_stream.get_repository()
    first = _send(family, "第一个任务")
    second = _send(family, "第二个任务")
    for mid in [first, second]:
        repository.set_input_state(family["facade"], mid, "failed")
    command = _send(family, "continue")
    assert _view(family, command)["status"] == "choose"
    assert {item["message_id"] for item in _view(family, command)["candidates"]} == {first, second}
    chosen = _send(family, "continue", quote=first)
    assert _view(family, chosen)["original_message_id"] == first
    assert repository.input_state(family["facade"], second)["state"] == "failed"
    event = {"payload": {"resident_id": family["facade"], "message_id": first},
             "occurred_at": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()}
    family_recovery.routing_failed(event, "投递步骤失败")
    assert _view(family, chosen)["status"] == "failed"
    assert _view(family, chosen)["error"]["message"] == "投递步骤失败"
    assert repository.input_state(family["facade"], chosen)["state"] == "failed"


@pytest.mark.parametrize("prior_state,new_state", [
    ("running", "queued"), ("running", "running"),
    ("completed", "queued"), ("completed", "failed"), ("running", "failed"),
])
def test_historical_continue_does_not_hide_other_original_requests(family, prior_state, new_state):
    """历史 continue 不跳过同时存在的原请求，失败优先且运行中不重投。"""
    repository = resident_conversation_stream.get_repository()
    first = family["ask"]("原请求一")
    second = family["ask"]("原请求二")
    links = family_facade.relay_links(_record(family))
    first_input = links[first]["message_id"]
    second_input = links[second]["message_id"]
    repository.set_input_state(family["wrong"], first_input, prior_state)
    repository.set_input_state(family["wrong"], second_input, new_state)
    historical = _send(family, "continue", quote=first)
    assert _view(family, historical)["original_message_id"] == first

    command = _send(family, "continue")
    result = _view(family, command)
    if prior_state == "running" and new_state != "failed":
        assert result["status"] == "choose"
        assert {item["message_id"] for item in result["candidates"]} == {first, second}
    else:
        assert result["original_message_id"] == second
    assert repository.input_state(family["wrong"], first_input)["state"] == prior_state
    assert family_facade.relay_links(_record(family)) == links


def test_unavailable_member_checkpoint_reports_error_without_routing_continue(family):
    """Family 缺失原输入检查点时显示恢复失败"""
    from management_portal.society_service.resident import input_checkpoints as resident_input_checkpoints

    root = _send(family, "已过期的执行")
    member_message, _ = _round(family["wrong"], state="failed", text="已过期的执行")
    family_facade.complete_relay((family["facade"], root), family["wrong"], member_message)
    # Checkpoints now belong to mailbox progress, not the execution-work snapshot.
    resident_input_checkpoints.forget(_find_resident(family["wrong"]), member_message)
    command = _send(family, "continue", quote=root)
    status = _view(family, command)
    assert status["status"] == "failed" and "检查点" in status["error"]
    assert family_recovery.arrival(_record(family), command) is None


def test_only_family_routing_failures_close_the_request_including_historical_paths(family, monkeypatch):
    """Family 只根据自身路由步骤的失败恢复原请求"""
    from management_portal.society_service.lineage import failure_notifications as lineage_failure_notifications; from management_portal.society_service.graph import paths as trigger_paths

    monkeypatch.setattr(lineage_failure_notifications, "notify", lambda *_a, **_k: None)
    root = _send(family, "带其他监听节点的请求")
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    set_role(family["steward"], family_id=facade["family"]["family_id"], role="router")

    def fail(node, occurrence):
        event = {"id": occurrence, "type": "resident.message_received", "occurred_at": trigger_paths.now(),
                 "payload": {"resident_id": family["facade"], "message_id": root}}
        path = trigger_paths.begin_event(facade["lineage_id"], node, event, cause_kind="input", cause_id=root)
        trigger_paths.event_settled(path, node, occurrence, error="执行失败")
        return path

    fail("unrelated-watcher", "event_unrelated")
    assert repository.input_state(family["facade"], root)["state"] == "queued"
    assert family_recovery.request_status(facade, root)["state"] == "routing"
    # The facade stays queued until the durable failure notification is consumed.
    with monkeypatch.context() as old_version:
        old_version.setattr(family_recovery, "routing_failed", lambda *_a, **_k: None)
        path = fail(family["steward"], "event_router")
    assert repository.input_state(family["facade"], root)["state"] == "queued"
    assert family_recovery.request_status(facade, root)["state"] == "routing"
    lineage_failure_notifications.notify_failed_path(path)
    assert repository.input_state(family["facade"], root)["state"] == "failed"


def test_saved_routing_intent_finishes_after_crash_but_does_not_revive_cancelled_control(family, monkeypatch):
    """Family 恢复意图跨进程中断完成且尊重取消"""
    from management_portal.society_service.state_store import get_lineage_data_store

    root = _send(family, "进程中断前的原请求")
    facade, repository = _record(family), resident_conversation_stream.get_repository()
    repository.set_input_state(family["facade"], root, "failed")
    with monkeypatch.context() as interrupted:
        interrupted.setattr(family_recovery, "handle", lambda *_a: True)
        command = _send(family, "continue", quote=root)
    with get_lineage_data_store().family_relays.transaction(facade["lineage_id"], family["facade"]) as state:
        state["recoveries"][command].update(status="routing", route_occurrence=command, request_message_id=root,
                                           requested_at=repository.input_state(family["facade"], command)["updated_at"])
    family_recovery.handle(facade, command)
    assert repository.input_state(family["facade"], root)["state"] == "queued"
    # Cancel the control while still queued. Later failure and completion
    # callbacks must leave that first terminal receipt intact.
    repository.set_input_state(family["facade"], command, "cancelled")
    repository.set_input_state(family["facade"], root, "failed")
    family_recovery.handle(facade, command)
    assert repository.input_state(family["facade"], root)["state"] == "failed"
    family_recovery.relay_completed(facade, root)
    assert repository.input_state(family["facade"], command)["state"] == "cancelled"
    assert family_recovery.arrival(facade, command) is None


def test_completed_retry_is_observed_and_other_users_cannot_resume_the_request(family, monkeypatch):
    """Family 已完成请求不重复启动且恢复验证请求者"""
    from management_portal.society_service.resident import directory_domain as resident_directory_domain

    repository = resident_conversation_stream.get_repository()
    root = _send(family, "仅请求者和门面 owner 可恢复")
    member_message, _ = _round(family["wrong"], state="failed")
    family_facade.complete_relay((family["facade"], root), family["wrong"], member_message)
    monkeypatch.setattr(resident_access, "can_manage", lambda *_a: False)
    denied = _send(family, "continue", quote=root, actor="CASE-A")
    assert _view(family, denied)["status"] == "unavailable"
    assert repository.input_state(family["wrong"], member_message)["state"] == "failed"
    _send(family, "continue", quote=root)
    repository.set_input_state(family["wrong"], member_message, "completed")
    command = _send(family, "continue")
    assert _view(family, command)["original_message_id"] == root
    assert _view(family, command)["status"] == "completed"


def test_script_quota_review_is_visible_until_a_new_routing_attempt(lineage, monkeypatch):
    """A Steward review is visible while its own input remains open."""
    from management_portal.society_service.resident import protocol
    from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT

    monkeypatch.setattr(protocol, "deliver_resident_input", REAL_DELIVER_RESIDENT_INPUT)
    result = run("Familize", {"lineage_id": lineage, "resident_ids": [resident(lineage, "A")]}).raise_for_error()
    body = graph(lineage)
    block = next(block for block in body["function_blocks"] if block["id"] == result["function_block_id"])
    family = block["family"]
    root = _send(family, "scope review")
    facade = _record(family)
    notice = run("DeliverMessage", {"resident_id": family["steward"],
        "business_ref": f"family-review/{family['facade']}/message/{root}",
        "message": {"content_parts": [{"type": "text", "text": "scope review"}]}}).raise_for_error()["message_id"]

    def progress():
        shown = family_facade.project_messages(facade, [{"role": "user", "message_id": root}],
                                               input_states={root: "queued"})
        return shown[0]["relay"]

    assert progress()["state"] == "scope_review"
    repo = resident_conversation_stream.get_repository()
    repo.set_input_state(family["steward"], notice, "running")
    assert progress()["state"] == "scope_review"
    repo.set_input_state(family["steward"], notice, "completed")
    assert progress()["state"] == "routing"


def test_continue_checks_two_hundred_queued_requests_in_one_batch(family, monkeypatch):
    from management_common.postgres.database import PostgresConnection
    from management_portal.society_service.state_store import get_lineage_data_store

    facade = _record(family)
    owner = facade["resident_id"]
    requests = [f"msg_{i:016x}" for i in range(200)]
    with get_lineage_data_store().database.transaction() as connection:
        connection.execute("INSERT INTO conversation_states(resident_id) VALUES(%s) ON CONFLICT DO NOTHING", (owner,))
        connection.executemany("""INSERT INTO conversation_input_states(resident_id,message_id,state,updated_at)
            VALUES(%s,%s,'queued',now())""", [(owner, mid) for mid in requests])
    queries = []
    original = PostgresConnection.execute

    def counted(connection, statement, parameters=None, **kwargs):
        queries.append(statement)
        return original(connection, statement, parameters, **kwargs)

    monkeypatch.setattr(PostgresConnection, "execute", counted)
    result = family_recovery._request_statuses(facade, requests, status_only=True)
    assert result == {mid: {"state": "routing"} for mid in requests}
    assert len(queries) < 25


def test_withdrawal_closes_waiting_route_command_without_another_arrival(family):
    facade, repo = _record(family), resident_conversation_stream.get_repository()
    root = _send(family, "撤回重试中的请求")
    repo.set_input_state(family["facade"], root, "failed")
    command = _send(family, "continue", quote=root)
    assert repo.input_state(family["facade"], command)["state"] == "queued"
    family_facade.withdraw_request(facade, root, "sample_admin", manager=False)
    assert repo.input_state(family["facade"], command)["state"] == "completed"
    assert _view(family, command)["status"] == "cancelled"
    assert family_recovery.arrival(facade, command) is None


@pytest.mark.parametrize("terminal", ["failed", "completed"])
def test_saved_routing_command_settles_on_newer_terminal_fact(family, terminal):
    facade, repo = _record(family), resident_conversation_stream.get_repository()
    owner = family["facade"]
    root = _send(family, "已重试的原请求")
    repo.set_input_state(owner, root, "failed")
    command = _send(family, "continue", quote=root)
    # Interrupt settlement after the root has ended, leaving only its control queued.
    error = {"message": "本轮路由失败"} if terminal == "failed" else None
    repo.set_input_state(owner, root, terminal, error=error)
    assert family_recovery.arrival(facade, command) is None
    assert repo.input_state(owner, command)["state"] == terminal
    if error:
        assert repo.input_state(owner, command)["error"] == error
    assert family_recovery.arrival(facade, command) is None
    assert repo.input_state(owner, root)["state"] == terminal


def test_continue_does_not_reopen_a_failed_copy_during_reassignment(family):
    from management_portal.society_service import invariant_locks

    owner = family["facade"]
    root = _send(family, "原成员失败，改派中")
    member_mid, _ = _round(family["wrong"], state="failed", text="原成员失败，改派中")
    family_facade.complete_relay((owner, root), family["wrong"], member_mid)
    with invariant_locks.family_reassignment_lock(owner, root) as acquired:
        assert acquired
        command = _send(family, "continue", quote=root)
    repo = resident_conversation_stream.get_repository()
    assert repo.input_state(family["wrong"], member_mid)["state"] == "failed"
    assert repo.input_state(owner, command)["state"] == "completed"
    assert family_recovery.arrival(_record(family), command) is None


def test_outer_reassignment_only_displaces_exact_nested_copy(family, monkeypatch):
    """外层改派只影响两层承接关系都吻合的副本，引用相同的其他输入仍可恢复。"""
    from management_portal.society_service.family import relay_ledger
    from tests.support.family_reassign_test_support import _register

    outer, inner, target = family["facade"], family["wrong"], family["right"]
    leaf = _register("实际承接成员")
    set_role(inner, family_id="fbi_nestedretry1", actor="sample_admin")
    root = family["ask"]("嵌套改派")
    nested = family_facade.relay_links(_find_resident(outer))[root]["message_id"]
    mid, _ = _round(leaf, state="failed")
    relay_ledger.record_relay_link(_find_resident(inner), nested, leaf, mid)
    mark = {"business_ref": family_facade.relay_mark(inner, nested)}
    candidates = {(leaf, mid): mark, (target, mid): mark, (leaf, nested): mark}
    assert not relay_ledger.displaced_inputs(candidates)

    from types import SimpleNamespace
    from management_portal.society_service.domain_ports import execution_port

    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": []}))
    run("ReassignRequest", {
        "resident_id": outer, "message_id": root, "member_id": target,
    }, actor="sample_admin").raise_for_error()
    assert relay_ledger.displaced_inputs(candidates) == {(leaf, mid)}
