"""Admission latency contracts with real persistence and controlled slow dependencies.

:aspects: functional, performance


:module: resident.identity
"""
from tests.support import society_publication_test_support as pub
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest

from management_portal.society_service import invariant_locks, lifecycle; from management_portal.society_service.lineage import data_residents as lineage_data_residents, message_events as lineage_message_events; from management_portal.society_service.resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work, protocol as resident_protocol, input_queue_domain as resident_input_queue_domain
from management_portal.society_service.domain_ports import execution_port
from tests.support.resident_execution_test_support import resident_record, input_delivery  # noqa: F401


def send(record, suffix="a", text="A durable input"):
    return resident_protocol.deliver_resident_input({
        "resident_id": record["resident_id"],
        "message": {"message_id": "msg_" + suffix * 32, "role": "user",
                    "content_parts": [{"type": "text", "text": text}]},
    }, "CASE-A")


def configure_queue(record, **changes):
    from management_portal.society_service.isa import residents
    from tests.support.prompt_injection_test_support import _invocation
    rid = record["resident_id"]
    result = residents.update_resident_settings(_invocation("UpdateResidentSettings", resident_id=rid, changes=changes))
    assert all(result["settings"][key] == value for key, value in changes.items())
    assert not result["next_turn_fields"]


def test_auto_merge_waiting_tail_keeps_order_and_replay_identity(input_delivery):
    configure_queue(input_delivery, auto_merge=True)
    first = send(input_delivery)
    ids = [send(input_delivery, key, key)["message_id"] for key in "bcd"]
    assert send(input_delivery, "d", "d")["message_id"] == ids[-1]
    job = resident_execution_work.read(input_delivery)
    assert job["user_message_id"] == first["message_id"]
    group, = job["queue"]
    assert [member["user_message_id"] for member in group["mailbox_members"]] == ids
    configure_queue(input_delivery, auto_merge=False)
    send(input_delivery, "e")
    assert len(resident_execution_work.read(input_delivery)["queue"]) == 2


@pytest.mark.parametrize("stopping", [True, False])
def test_auto_inject_prefers_running_turn_and_falls_back_to_merge(input_delivery, stopping):
    configure_queue(input_delivery, auto_inject=True, auto_merge=True)
    previous = prepare_injection(input_delivery)
    if stopping:
        job = resident_execution_work.read(input_delivery)
        job["stop_requested_at"] = "2026-10-14T00:01:00Z"
        resident_execution_work.write(input_delivery, job)
    fresh = send(input_delivery, "e")["message_id"]
    send(input_delivery, "e")
    job = resident_execution_work.read(input_delivery)
    waiting, = job["queue"]
    if stopping:
        assert not job.get("send_now_inputs")
        assert [item["user_message_id"] for item in waiting["mailbox_members"]] == [previous, fresh]
    else:
        assert waiting["user_message_id"] == previous
        pending, = job["send_now_inputs"]
        assert pending["user_message_id"] == fresh
        assert pending["active_turn_input"]["control_id"]


def test_automatic_queue_closed_intake_and_split(input_delivery):
    rid = input_delivery["resident_id"]
    configure_queue(input_delivery, auto_inject=True, auto_merge=True)
    resident_protocol.change_resident_state(rid, "CASE-A", state_domain="intake", transition="close")
    ids = [send(input_delivery, key, key)["message_id"] for key in "ab"]
    job = resident_execution_work.read(input_delivery)
    assert not job.get("send_now_inputs") and not job.get("execution_id")
    group, = job["queue"]
    assert [item["user_message_id"] for item in group["mailbox_members"]] == ids
    resident_protocol.split_resident_queue_item(rid, "CASE-A", group["user_message_id"])
    assert [item["user_message_id"] for item in resident_execution_work.read(input_delivery)["queue"]] == ids


def test_auto_queue_unsupported_injection_merges_other_sender(input_delivery, monkeypatch):
    from management_portal.society_service.resident import execution_provider
    from types import SimpleNamespace

    configure_queue(input_delivery, auto_inject=True, auto_merge=True)
    previous = prepare_injection(input_delivery)
    job = resident_execution_work.read(input_delivery)
    job["queue"][0]["actor"] = "CASE-B"
    resident_execution_work.write(input_delivery, job)
    provider = execution_provider.provider_for(input_delivery)
    caps = mock.Mock(wraps=provider.capabilities, supports_active_turn_input=False)
    monkeypatch.setattr(execution_provider, "provider_for", lambda *_: SimpleNamespace(capabilities=caps))
    fresh = send(input_delivery, "f")["message_id"]
    job = resident_execution_work.read(input_delivery)
    assert not job.get("send_now_inputs")
    group, = job["queue"]
    assert group["actor"] == input_delivery["resident_id"]
    assert [item["user_message_id"] for item in group["mailbox_members"]] == [previous, fresh]


@pytest.mark.parametrize("response", ["refused", "delivered"])
def test_auto_injection_delivery_is_durable(input_delivery, monkeypatch, response):
    rid = input_delivery["resident_id"]
    configure_queue(input_delivery, auto_inject=True)
    previous = prepare_injection(input_delivery)
    service = mock.Mock()
    service.input_control.return_value = None
    def append(eid, **kwargs):
        assert not invariant_locks.lock_held()
        if response == "refused":
            raise ValueError("turn has ended")
        return dict(status=response, execution_id=eid, control_id=kwargs["control_id"])
    service.append_input.side_effect = append
    monkeypatch.setattr(execution_port, "service", lambda: service)
    fresh = send(input_delivery, "f")["message_id"]
    service.append_input.assert_not_called()
    pub.drain(rid)
    service.append_input.assert_called_once()
    job = resident_execution_work.read(input_delivery)
    assert not resident_execution_work.send_now_inputs(job)
    assert [item["user_message_id"] for item in job["queue"]] == (
        [fresh, previous] if response == "refused" else [previous])
    if response == "delivered":
        assert resident_conversation_stream.get_repository().input_state(rid, fresh)["state"] == "completed"


def test_plain_admission_never_loads_workspace_or_projects_inline(input_delivery, monkeypatch):
    """普通消息受理不解析工作目录或同步发布展示

    普通消息受理不解析工作目录或同步发布展示。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    monkeypatch.setattr(lineage_data_residents, "residents_from_rows", lambda *a, **kw: pytest.fail("Workspace hydration during admission"))
    monkeypatch.setattr(resident_execution_work, "project_latest_conversation_state", lambda *a, **kw: pytest.fail("inline projection"))
    monkeypatch.setattr(lineage_message_events, "wake_watchers", lambda *a, **kw: pytest.fail("inline watcher dispatch"))
    first = send(input_delivery)
    second = send(input_delivery, "b", "Next input")
    assert first["accepted"] and second["accepted"]
    assert "state" not in first and "cursor" not in first
    assert pub.pending_ids() == [input_delivery["resident_id"]]
    repository = resident_conversation_stream.get_repository()
    assert repository.message(input_delivery["resident_id"], first["message_id"]) is not None
    assert repository.input_state(input_delivery["resident_id"], first["message_id"])["state"] == "queued"
    assert send(input_delivery)["message_id"] == first["message_id"]
    job = resident_execution_work.read(input_delivery)
    assert [item["user_message_id"] for item in job["queue"]] == [second["message_id"]]


def test_plain_admission_uses_real_command_and_context_preparation(resident_record, monkeypatch):
    """普通消息使用真实命令和引用准备，受理阶段不读取 Workspace。"""
    monkeypatch.setattr(lineage_data_residents, "residents_from_rows", lambda *a, **kw: pytest.fail("Workspace hydration during admission"))
    result = send(resident_record)
    assert result["accepted"]
    assert resident_conversation_stream.get_repository().input_state(
        resident_record["resident_id"], result["message_id"],
    )["state"] == "queued"


def test_unquoted_preparation_leaves_identity_check_to_admission(input_delivery, monkeypatch):
    """无引用准备不重复读身份；真实受理仍读取当前身份并检查权限。"""
    from management_portal.society_service.resident import intake_domain as resident_intake_domain, record_domain as resident_record_domain

    reads = []
    original = resident_record_domain.find_resident_for_admission

    def read(rid):
        reads.append(rid)
        return original(rid)

    monkeypatch.setattr(resident_record_domain, "find_resident_for_admission", read)
    request = resident_intake_domain._input_request(
        input_delivery["resident_id"], "CASE-A", "No quote", None, "", "", (),
        "enqueue_and_trigger", "", None, "msg_" + "d" * 32, None, "", "", None,
    )
    assert not reads and not request.quote
    assert resident_intake_domain._admit_input(request)["accepted"]
    assert input_delivery["resident_id"] in reads
    monkeypatch.setattr(resident_record_domain, "resolve_resident_admission_target",
                        lambda *a, **kw: pytest.fail("duplicate delivery resolution"))
    assert send(input_delivery, "e")["accepted"]


def test_unquoted_delivery_does_not_skip_fresh_missing_target(input_delivery, monkeypatch):
    from management_portal.society_service.resident import record_domain as resident_record_domain

    monkeypatch.setattr(resident_record_domain, "find_resident_for_admission", lambda rid: None)
    with pytest.raises(KeyError, match="resident not found"):
        send(input_delivery)
    assert resident_conversation_stream.get_repository().message(
        input_delivery["resident_id"], "msg_" + "a" * 32,
    ) is None


def test_empty_quote_does_not_read_chat_history(monkeypatch):
    from management_portal.society_service import message_quotes

    monkeypatch.setattr(resident_conversation_stream, "get_repository",
                        lambda: pytest.fail("unused quote history lookup"))
    for quote in (None, {}):
        assert message_quotes.accept({"resident_id": "resident_000000000001"}, quote,
                                     reader="CASE-A", message_id="msg_" + "a" * 32) == {}


def test_image_cleanup_failure_retries_without_rejecting_admitted_input(input_delivery, monkeypatch):
    """图片清理仅在后台加载完整记录后执行，失败保留发布待办。"""
    from management_portal.society_service.resident import media_domain as resident_media_domain

    calls = []

    def cleanup(record):
        calls.append(record)
        assert record["owned_workspace"]["path"] == input_delivery["owned_workspace"]["path"]
        if len(calls) == 1:
            raise OSError("image cleanup unavailable")
        return []

    monkeypatch.setattr(resident_media_domain, "cleanup_expired_input_images", cleanup)
    result = send(input_delivery)
    assert result["accepted"] and not calls
    rid = input_delivery["resident_id"]
    with pytest.raises(OSError, match="image cleanup unavailable"):
        pub.drain(rid)
    assert pub.pending_ids() == [rid]
    assert resident_conversation_stream.get_repository().input_state(rid, result["message_id"])["state"] in {"queued", "running"}
    pub.drain(rid)
    assert len(calls) == 2
    assert pub.pending_ids() == []


def test_admission_rolls_back_input_with_failed_job_commit(input_delivery, monkeypatch):
    """任务提交失败时原子回滚消息和发布待办

    任务提交失败时原子回滚消息和发布待办。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    store = resident_catalog.get_catalog().state_store
    monkeypatch.setattr(store, "put_resident_execution_record", mock.Mock(side_effect=RuntimeError("commit failed")))
    with pytest.raises(RuntimeError, match="commit failed"):
        send(input_delivery)
    assert pub.pending_ids() == []
    assert resident_conversation_stream.get_repository().message(input_delivery["resident_id"], "msg_" + "a" * 32) is None


def test_projection_failure_recovers_and_ack_cannot_delete_newer_delivery(input_delivery, monkeypatch):
    """展示发布失败可恢复且不删除并发新消息待办

    展示发布失败可恢复且不删除并发新消息待办。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    rid = input_delivery["resident_id"]
    send(input_delivery)
    projection = resident_execution_work.project_latest_conversation_state
    monkeypatch.setattr(resident_execution_work, "project_latest_conversation_state", mock.Mock(side_effect=RuntimeError("slow storage unavailable")))
    with pytest.raises(RuntimeError, match="storage unavailable"):
        pub.drain(rid)
    assert pub.pending_ids() == [rid]
    events = []
    monkeypatch.setattr(lineage_message_events, "wake_watchers", lambda record, mid: events.append(mid))
    def publish_and_accept_next(*args, **kwargs):
        projection(*args, **kwargs)
        send(input_delivery, "b", "Arrived during projection")
    monkeypatch.setattr(resident_execution_work, "project_latest_conversation_state", publish_and_accept_next)
    pub.drain(rid)
    assert pub.pending_ids() == [rid]
    monkeypatch.setattr(resident_execution_work, "project_latest_conversation_state", projection)
    pub.recover()
    assert pub.pending_ids() == []
    assert events == ["msg_" + "a" * 32, "msg_" + "b" * 32]


def test_failed_wake_does_not_turn_committed_send_into_failure(input_delivery, monkeypatch):
    """后台唤醒失败仍返回持久受理成功

    后台唤醒失败仍返回持久受理成功。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    monkeypatch.setattr(lifecycle, "notify_execution_binding", mock.Mock(side_effect=RuntimeError("coordinator unavailable")))
    assert send(input_delivery)["accepted"]
    assert pub.pending_ids() == [input_delivery["resident_id"]]


def prepare_injection(record):
    mid = "msg_" + "b" * 32
    resident_execution_work.write(record, {
        "execution_id": "execution-" + "1" * 24, "actor": "CASE-A",
        "submitted_at": "2026-10-14T00:00:00Z", "queue": [{
            "user_message_id": mid, "actor": "CASE-A", "raw_message": "Additional input",
            "effective_message": "Additional input", "input_message": {
                "message_id": mid, "role": "user", "author_id": "CASE-A",
                "content_parts": [{"type": "text", "text": "Additional input"}],
                "created_at": "2026-10-14T00:00:00Z",
            },
        }],
    })
    return mid


@pytest.mark.parametrize("status", ["delivered", "pending", "refused"])
def test_injection_ack_is_durable_and_dispatch_is_unlocked(input_delivery, monkeypatch, status):
    """立即注入先持久受理并在状态锁外投递

    立即注入先持久受理并在状态锁外投递。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    rid = input_delivery["resident_id"]
    mid = prepare_injection(input_delivery)
    service = mock.Mock()
    service.input_control.return_value = None
    def append(*args, **kwargs):
        assert not invariant_locks.lock_held()
        if status == "refused":
            raise ValueError("turn has ended")
        return dict(status=status, execution_id=args[0], control_id=kwargs["control_id"])
    service.append_input.side_effect = append
    monkeypatch.setattr(execution_port, "service", lambda: service)
    prompt = resident_input_queue_domain._running_turn_prompt
    def prepare(*args, **kwargs):
        assert not invariant_locks.lock_held()
        return prompt(*args, **kwargs)
    monkeypatch.setattr(resident_input_queue_domain, "_running_turn_prompt", prepare)
    with monkeypatch.context() as admission:
        admission.setattr(lineage_data_residents, "residents_from_rows",
                          lambda *a, **kw: pytest.fail("Workspace hydration during injection admission"))
        receipt = resident_protocol.inject_queued_input_into_active_turn(rid, "CASE-A", mid)
    assert receipt["accepted"] and not receipt["injected"] and receipt["delivery_status"] == "pending"
    assert not any(item['message_id'] == mid for item in receipt['queue']['items'])
    assert [item['message_id'] for item in receipt['queue']['receiving']] == [mid]
    snapshot = resident_conversation_stream.get_repository().current_projection(rid)
    assert snapshot['queue']['receiving'] == receipt['queue']['receiving']
    service.append_input.assert_not_called()
    assert resident_protocol.inject_queued_input_into_active_turn(rid, "CASE-A", mid)["already_injected"]
    pub.drain(rid)
    service.append_input.assert_called_once()
    job = resident_execution_work.read(input_delivery)
    if status == "delivered":
        assert not resident_execution_work.send_now_inputs(job)
        assert resident_conversation_stream.get_repository().input_state(rid, mid)["state"] == "completed"
    elif status == "pending":
        assert resident_execution_work.send_now_inputs(job)[0]["user_message_id"] == mid
    else:
        assert job["queue"][0]["user_message_id"] == mid


def test_blocked_projection_does_not_block_next_send(input_delivery, monkeypatch):
    """展示发布阻塞时仍能受理下一条消息

    展示发布阻塞时仍能受理下一条消息。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    send(input_delivery)
    entered, release = threading.Event(), threading.Event()
    original = resident_execution_work.project_latest_conversation_state
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(resident_execution_work, "project_latest_conversation_state", slow)
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = executor.submit(pub.drain, input_delivery["resident_id"])
        try:
            assert entered.wait(2)
            assert executor.submit(send, input_delivery, "b", "Second input").result(timeout=2)["accepted"]
        finally:
            release.set()
        pending.result(timeout=5)


@pytest.mark.parametrize("change", ["stop", "replace"])
def test_injection_preparation_revalidates_turn_without_blocking_state(input_delivery, monkeypatch, change):
    """注入准备期间允许停止且防止投递到替换轮次

    注入准备期间允许停止且防止投递到替换轮次。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    rid = input_delivery["resident_id"]
    mid = prepare_injection(input_delivery)
    service = mock.Mock()
    service.input_control.return_value = None
    monkeypatch.setattr(execution_port, "service", lambda: service)
    resident_protocol.inject_queued_input_into_active_turn(rid, "CASE-A", mid)
    entered, release = threading.Event(), threading.Event()
    prepare = resident_input_queue_domain._running_turn_prompt
    def slow(*args):
        entered.set()
        assert release.wait(5)
        return prepare(*args)
    monkeypatch.setattr(resident_input_queue_domain, "_running_turn_prompt", slow)
    from management_portal.society_service.resident.record_domain import state_lock as _state_lock
    def change_turn():
        with _state_lock(rid):
            current = resident_execution_work.read(input_delivery)
            if change == "stop":
                current["stop_requested_at"] = "2026-10-16T00:00:00Z"
            else:
                current["execution_id"] = "execution-" + "2" * 24
            resident_execution_work.write(input_delivery, current)
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = executor.submit(pub.drain, rid)
        try:
            assert entered.wait(2)
            executor.submit(change_turn).result(timeout=2)
        finally:
            release.set()
        pending.result(timeout=5)
    service.append_input.assert_not_called()
    current = resident_execution_work.read(input_delivery)
    if change == "stop":
        assert current["queue"][0]["user_message_id"] == mid
    else:
        assert current["execution_id"] == "execution-" + "2" * 24


def test_admission_and_streaming_state_preserve_event_cursor_order(input_delivery, monkeypatch):
    """消息受理与流式状态并发写入保持事件游标顺序

    消息受理与流式状态并发写入保持事件游标顺序。使用真实持久层和受控依赖验证消息身份、恢复及并发边界。
    """
    rid = input_delivery["resident_id"]
    repository = resident_conversation_stream.get_repository()
    entered, release, writer_started = threading.Event(), threading.Event(), threading.Event()
    record_event = repository.events.record_event
    def pause_initial_input(connection, resident_id, event_type, payload, **kwargs):
        if kwargs.get("subject_id") == "msg_" + "a" * 32:
            entered.set()
            assert release.wait(5)
        return record_event(connection, resident_id, event_type, payload, **kwargs)
    monkeypatch.setattr(repository.events, "record_event", pause_initial_input)
    def publish_state():
        writer_started.set()
        return repository.set_state(rid, {"work_state": "running", "active_message_id": "msg_" + "b" * 32,
                                          "queued_count": 0, "intake_state": "open"})
    with ThreadPoolExecutor(max_workers=2) as executor:
        admission = executor.submit(send, input_delivery)
        try:
            assert entered.wait(2)
            streaming = executor.submit(publish_state)
            assert writer_started.wait(2)
            with pytest.raises(TimeoutError):
                streaming.result(timeout=0.1)
        finally:
            release.set()
        assert admission.result(timeout=5)["accepted"]
        streaming.result(timeout=5)
    events = repository.events_after(rid, 0)["events"]
    assert [event["cursor"] for event in events] == list(range(1, len(events) + 1))
    assert any(event["payload"].get("input_state", {}).get("message_id") == "msg_" + "a" * 32 for event in events)


def test_new_waiting_input_does_not_rebuild_or_rewrite_the_queue(input_delivery, monkeypatch):
    from management_portal.society_service.lineage import data_mailbox
    from management_portal.society_service.resident import execution_storage

    rid = input_delivery["resident_id"]
    first, earlier = send(input_delivery), send(input_delivery, "b", "old")
    store = resident_conversation_stream.get_repository().state_store

    def snapshot():
        with store.database.read() as connection:
            prior = connection.execute(
                "SELECT xmin::text, position, item_json FROM resident_mailbox WHERE resident_id=%s AND message_id=%s",
                (rid, earlier["message_id"]),
            ).fetchone()
            head = connection.execute(
                "SELECT revision, execution_id, preparation_json, event_cursor FROM resident_execution_work WHERE resident_id=%s",
                (rid,),
            ).fetchone()
            return dict(prior), dict(head)

    old, original = snapshot()
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            pytest.fail("An append should not materialize the queue or rewrite the active execution")
        patch.setattr(data_mailbox, "mailbox_queues", unexpected)
        patch.setattr(data_mailbox, "sync_mailbox_queue", unexpected)
        patch.setattr(execution_storage, "put", unexpected)
        from management_common.postgres.database import PostgresConnection
        owner, statements = threading.get_ident(), []
        execute = PostgresConnection.execute

        def measured(connection, statement, *args, **kwargs):
            if threading.get_ident() == owner:
                statements.append(statement)
            return execute(connection, statement, *args, **kwargs)

        patch.setattr(PostgresConnection, "execute", measured)
        newest = send(input_delivery, "c", "new")
        assert 0 < len(statements) <= 18
        assert sum("INSERT INTO resident_mailbox" in sql for sql in statements) == 1
        assert not any("UPDATE resident_mailbox" in sql for sql in statements)
    prior, current = snapshot()
    assert old == prior
    assert old["item_json"]["plain_text_in_mailbox"] is True
    assert not {"raw_message", "message", "effective_message"} & old["item_json"].keys()
    assert current.pop("revision") > original.pop("revision")
    assert current == original
    assert send(input_delivery, "c", "new")["message_id"] == newest["message_id"]
    with pytest.raises(ValueError):
        send(input_delivery, "c", "changed")
    job = resident_execution_work.read(input_delivery)
    assert job["user_message_id"] == first["message_id"]
    assert [item["user_message_id"] for item in job["queue"]] == [earlier["message_id"], newest["message_id"]]
    assert [item["input_message"]["content_parts"][0]["text"] for item in job["queue"]] == ["old", "new"]
    for field in ("raw_message", "message", "effective_message"):
        assert [item[field] for item in job["queue"]] == ["old", "new"]
    assert store.mailbox_entry(rid, earlier["message_id"])["item"]["raw_message"] == "old"


def test_failed_tail_publication_rolls_back_message_and_revision(input_delivery, monkeypatch):
    from management_portal.society_service.resident import delivery_storage

    rid = input_delivery["resident_id"]
    send(input_delivery)
    repository = resident_conversation_stream.get_repository()
    store = repository.state_store
    before = store.resident_execution_record_with_revision(rid)
    mid = "msg_" + "b" * 32
    publish = delivery_storage.enqueue

    def fail_after_publish(*args, **kwargs):
        publish(*args, **kwargs)
        raise RuntimeError("interrupted before commit")

    with monkeypatch.context() as patch:
        patch.setattr(delivery_storage, "enqueue", fail_after_publish)
        with pytest.raises(RuntimeError, match="interrupted before commit"):
            send(input_delivery, "b")
    assert store.resident_execution_record_with_revision(rid) == before
    assert store.mailbox_entry(rid, mid) is None
    with pytest.raises(KeyError):
        repository.input_status(rid, mid)
    assert send(input_delivery, "b")["accepted"]
    assert repository.input_status(rid, mid)["state"] == "queued"


@pytest.mark.parametrize("change", ["finished", "replaced", "cursor"])
def test_waiting_input_checks_turn_and_preserves_live_cursor(input_delivery, monkeypatch, change):
    """接纳队尾之前当前轮终止或替换必须回滚，仅事件游标推进则保留推进结果。"""
    rid = input_delivery["resident_id"]
    send(input_delivery)
    store = resident_conversation_stream.get_repository().state_store
    before = store.resident_execution_record_with_revision(rid)
    append = store.executions.append_waiting_input

    def after_change(connection, resident_id, execution_id, item, message):
        if change == "finished":
            connection.execute("""UPDATE resident_execution_work SET progress_json =
                progress_json || '{"outcome":"cancelled"}'::jsonb WHERE resident_id=%s""", (rid,))
        elif change == "replaced":
            connection.execute("UPDATE resident_execution_work SET execution_id='execution-replaced' WHERE resident_id=%s", (rid,))
        else:
            store.advance_resident_execution_cursor(rid, execution_id, 17)
        append(connection, resident_id, execution_id, item, message)

    monkeypatch.setattr(store.executions, "append_waiting_input", after_change)
    if change == "cursor":
        assert send(input_delivery, "b")["accepted"]
        assert resident_execution_work.turn_progress(rid)["execution_event_cursor"] == 17
    else:
        with pytest.raises(ValueError, match="Current execution changed"):
            send(input_delivery, "b")
        assert store.mailbox_entry(rid, "msg_" + "b"*32) is None
        assert store.resident_execution_record_with_revision(rid) == before


def test_derived_queue_text_requires_exact_equality(input_delivery):
    """仅完全相同的原文与准备结果可以共用正文，不同的提示、引文及特殊字符原样保留。"""
    send(input_delivery)
    raw = "行一\n<user-message>\n内容\n</user-message>"
    send(input_delivery, "b", raw)
    job = resident_execution_work.read(input_delivery)
    entry = job["queue"][0]
    assert entry["raw_message"] == raw
    entry["effective_message"] = entry["message"] = "引用\n" + raw
    resident_execution_work.write(input_delivery, job)
    restored = resident_execution_work.read(input_delivery)["queue"][0]
    assert restored["raw_message"] == raw
    assert restored["message"] == restored["effective_message"] == "引用\n" + raw


def test_queue_history_preserves_earlier_pages_without_repeating_text(input_delivery):
    """队列变化只存新增内容，跨页回放仍返回当时顺序和原文。"""
    from management_portal.society_service.resident.conversation_records import QUEUE_CHANGED

    repo = resident_conversation_stream.get_repository()
    rid = input_delivery["resident_id"]
    send(input_delivery)
    send(input_delivery, "b", "earlier-only")
    first = repo.publish_queue(rid)
    earlier = repo.queues([rid])[rid]
    assert first["payload"]["queue"] == earlier
    assert repo.publish_queue(rid) is None
    send(input_delivery, "c", "later-only")
    second = repo.publish_queue(rid)
    later = repo.queues([rid])[rid]
    assert len(later["items"]) == len(earlier["items"]) + 1
    with repo.state_store.database.read() as connection:
        payload = connection.execute(
            "SELECT payload_json FROM conversation_events WHERE resident_id=%s AND cursor=%s",
            (rid, second["cursor"]),
        ).fetchone()["payload_json"]
    assert len(payload["queue_values"]) == 1
    assert "earlier-only" not in str(payload) and str(payload).count("later-only") == 1

    def replay(after):
        return [event["payload"]["queue"] for event in repo.events_after(rid, after)["events"]
                if event["event_type"] == QUEUE_CHANGED]

    assert replay(first["cursor"] - 1) == [earlier, later]
    assert replay(second["cursor"] - 1) == [later]
    with repo.state_store.database.transaction() as connection:
        from management_portal.society_service.resident.conversation_records import compact_json
        connection.execute("UPDATE conversation_events SET payload_json=%s WHERE resident_id=%s AND cursor=%s",
                           (compact_json({"queue": later}), rid, second["cursor"]))
    assert repo.publish_queue(rid) is None
    assert replay(second["cursor"] - 1) == [later]
