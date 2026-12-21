""":importance: P1

:module: resident.identity
"""
import pytest

from tests.support.resident_execution_test_support import resident_record
from management_portal.society_service.resident import execution_work as work; from management_portal.society_service.graph import paths as trigger_paths
from management_portal.execution import execution_inputs
from management_portal.execution.agent_data.data_store import get_agent_data_store

AT = "2026-10-14T00:00:00Z"


def preparation(message="msg_primary"):
    item = {**work.new_item({"message_id": message, "role": "user", "author_id": "sample_admin",
                            "content_parts": [{"type": "text", "text": "inspect"}]}, "inspect", "inspect", AT),
            "actor": "sample_admin"}
    job = {}
    work.promote_queue_item(job, item, [], AT)
    return job


def test_prepare_cancel_retains_one_execution_and_input(resident_record):
    """准备阶段取消的执行保留同一执行记录与输入关联，状态为 cancelled

    :design: decision_71aa039e3211"""
    value = preparation()
    work.write(resident_record, value)
    identity = value["execution_id"]
    store = get_agent_data_store()
    assert store.execution(identity)["status"] == "preparing"
    assert work.read(resident_record)["execution_id"] == identity
    value.update(outcome="cancelled", finished_at=AT)
    work.write(resident_record, value)
    assert store.execution(identity)["status"] == "cancelled"
    assert execution_inputs.latest(store, resident_record["resident_id"], "msg_primary")["execution_id"] == identity


def test_two_event_inputs_share_independent_execution(resident_record):
    """两个事件触发的输入合并为一次执行，执行结束后两条触发路径都完成

    :design: decision_71aa039e3211"""
    lineage = resident_record["lineage_id"]
    resident = resident_record["resident_id"]
    paths = []
    for index in range(2):
        event = {"id": f"event_{index}", "type": "manual.triggered", "occurred_at": AT, "payload": {}}
        path = trigger_paths.begin_event(lineage, "event-source", event, cause_kind="input", cause_id=f"msg_source_{index}")
        event["payload"]["trigger_path_id"] = path
        trigger_paths.admit_resident(lineage, resident_id=resident, message_id=f"msg_input_{index}",
                                    trigger_path_id=path, source_wire_id="wire", event=event)
        trigger_paths.event_settled(path, "event-source", event["id"])
        paths.append(path)
    value = preparation("msg_input_0")
    value["mailbox_members"] = [{"message_id": "msg_input_1"}]
    work.write(resident_record, value)
    store = get_agent_data_store()
    identity = value["execution_id"]
    assert "trigger_path_id" not in store.execution(identity)
    for path in paths:
        data = trigger_paths.get(lineage, path)
        assert [e["execution_id"] for e in data["executions"]] == [identity]
        assert data["status"] == "active"
    store.begin_execution(execution_id=identity, agent_id=resident, provider="codex", actor_ref="sample_admin", started_at=AT)
    store.finish_execution(identity, status="completed", finished_at=AT)
    from management_portal.society_service.resident.conversation_stream import get_repository
    database = trigger_paths.data_store().database
    with pytest.raises(RuntimeError, match="abort input update"):
        with database.transaction():
            get_repository().set_input_state(resident, "msg_input_0", "completed", updated_at=AT)
            raise RuntimeError("abort input update")
    for index, path in enumerate(paths):
        assert trigger_paths.get(lineage, path)["status"] == "active"
        get_repository().set_input_state(resident, f"msg_input_{index}", "completed", updated_at=AT)
        assert trigger_paths.get(lineage, path)["status"] == "completed"
    event = trigger_paths.begin_resident_output(lineage, resident, "msg_input_0", at=AT)
    assert event.payload["trigger_path_id"] not in paths
    assert event.payload["cause"] == {"kind": "execution", "id": identity}
    replay = trigger_paths.begin_resident_output(lineage, resident, "msg_input_1", at=AT)
    assert replay.to_dict() == event.to_dict()
    output_path = event.payload["trigger_path_id"]
    delivery = {"event": event.to_dict(), "cursor": "1", "queued_at": AT}
    trigger_paths.delivery_waiting(lineage, "wire", delivery)
    trigger_paths.event_settled(output_path, resident, event.id)
    assert trigger_paths.get(lineage, output_path)["status"] == "active"
    assert trigger_paths.begin_resident_output(lineage, resident, "msg_input_1", at=AT) is None
    trigger_paths.delivery_settled(lineage, "wire", delivery)
    assert trigger_paths.begin_resident_output(lineage, resident, "msg_input_0", at=AT) is None


def test_input_replay_preserves_terminal_execution(resident_record):
    """已结束的执行不能再挂上新输入，重放原输入不改变它

    :design: decision_71aa039e3211"""
    value = preparation()
    work.write(resident_record, value)
    store = get_agent_data_store()
    identity = value["execution_id"]
    store.finish_execution(identity, status="failed", finished_at=AT)
    execution_inputs.attach(store, identity, [{"message_id": "msg_primary", "role": "primary", "accepted_at": AT}])
    with pytest.raises(ValueError, match="terminal"):
        execution_inputs.attach(store, identity, [{"message_id": "msg_other", "role": "info", "accepted_at": AT}])
    assert execution_inputs.latest(store, resident_record["resident_id"], "msg_other") is None


def test_router_completion_preserves_request_reference_through_event_storage(resident_record):
    """Router 执行完成后输出事件保留请求的 business_ref，转交脚本据此把消息交给成员

    :importance: P2"""
    from management_portal.society_service.family import definition as family_definition
    from tests.support.family_router_script_test_support import _run, FACADE, MESSAGE_ID, MEMBERS, STEWARD

    resident = resident_record["resident_id"]
    lineage = resident_record["lineage_id"]
    message_id = "msg_" + "3" * 32
    business_ref = f"family-route/{FACADE}/message/{MESSAGE_ID}"
    value = preparation(message_id)
    value["input_message"]["business_ref"] = business_ref
    work.write(resident_record, value)
    store = get_agent_data_store()
    store.finish_execution(value["execution_id"], status="completed", finished_at=AT)
    event = trigger_paths.begin_resident_output(lineage, resident, message_id, at=AT)
    path = trigger_paths.get(lineage, event.payload["trigger_path_id"])
    assert event.payload["input_business_ref"] == business_ref
    assert path["input"]["payload"]["input_business_ref"] == business_ref
    outcome, calls = _run(family_definition.FAMILY_ROUTE_RELAY_SCRIPT, {
        "event": path["input"], "arguments": {"members": MEMBERS, "steward": STEWARD, "threshold": 60},
        "packet": {"key": "route", "message": {"text": "arithmetic", "data": {
            "target": MEMBERS[0], "confidence": 99, "scope": "in"}}}, "endpoint": {},
    }, {"CheckRelayTarget": {"status": "ready"}, "RelayRequest": {"status": "relayed"}})
    assert outcome.status == "succeeded"
    assert [name for name, _ in calls] == ["CheckRelayTarget", "RelayRequest"]
    assert calls[1:] == [("RelayRequest", {
        "resident_id": FACADE, "message_id": MESSAGE_ID, "member_id": MEMBERS[0]})]


def test_invalid_preparation_rolls_back_execution_and_inputs(resident_record):
    """含未知字段的执行准备被拒绝，执行与输入记录一起回滚

    :design: decision_71aa039e3211"""
    value = preparation()
    value["unowned_field"] = "rejected"
    with pytest.raises(ValueError, match="Unknown"):
        work.write(resident_record, value)
    store = get_agent_data_store()
    assert store.execution(value["execution_id"]) is None
    assert execution_inputs.latest(store, resident_record["resident_id"], "msg_primary") is None


@pytest.mark.parametrize("role", ["router", "steward"])
def test_missing_operating_account_keeps_one_preparation(resident_record, monkeypatch, role):
    from management_portal.society_service.resident import backend, execution_domain as domain
    from management_portal.society_service.family.availability import availability_reason

    job = preparation()
    work.write(resident_record, job)
    record = {**resident_record, "backend_route_id": "", "intake_open": True, "family": {"role": role}}
    monkeypatch.setattr(backend, "session_record", lambda _: {})
    from management_portal.execution.accounts import selection
    monkeypatch.setattr(selection, "observations", lambda: [])
    assert availability_reason(record, operating_role=True)[0] == "account_unconfigured"
    for _ in range(2):
        assert domain._prepare_resident_continuation(record) is None
    current = work.read(record)
    assert current["execution_id"] == job["execution_id"]
    assert current["user_message_id"] == job["user_message_id"]
    assert work.can_preserve_for_session_restart(current)
    assert get_agent_data_store().execution(job["execution_id"])["status"] == "preparing"


def test_unconfigured_preparation_ends_while_temporarily_unavailable_account_can_retry(resident_record, monkeypatch):
    from management_portal.society_service.resident import execution_domain as domain
    from management_portal.society_service.resident.default_backend import AccountChoiceRequired
    from management_portal.execution.accounts.accounts import DefaultAccountUnavailable

    job = preparation()
    work.ensure_execution_id(job)
    work.write(resident_record, job)

    def unavailable(*_):
        raise DefaultAccountUnavailable("temporarily unavailable")

    monkeypatch.setattr(domain, "bind_before_execution", unavailable)
    assert domain._prepare_resident_continuation(resident_record) is None
    assert get_agent_data_store().execution(job["execution_id"])["status"] == "preparing"

    def missing(*_):
        raise AccountChoiceRequired("尚未选择执行账号")

    monkeypatch.setattr(domain, "bind_before_execution", missing)
    rid, continuation = domain._prepare_resident_continuation(resident_record)
    domain.run_resident_execution(rid, continuation)
    final = get_agent_data_store().execution(job["execution_id"])
    assert final["status"] == "failed" and "尚未选择执行账号" in final["error"]
    from management_portal.society_service.resident.conversation_stream import get_repository
    repo = get_repository()
    repo.publish_archived_input_state(rid, "msg_primary")
    state = repo.input_state(rid, "msg_primary")
    assert state["error"]["code"] == "execution_account_required"
    assert state["error"]["details"]["retryable"] is False
    assert not work.read(resident_record).get("execution_id")
