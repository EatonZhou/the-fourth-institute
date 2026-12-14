"""Stop commits exact-input intent independently of slow Conversation storage.

:importance: P2


:module: resident.identity
"""
from tests.support import society_publication_test_support as pub
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest import mock

import pytest

from management_portal.society_service import invariant_locks, lifecycle; from management_portal.society_service.lineage import data_residents as lineage_data_residents, message_events as lineage_message_events; from management_portal.society_service.resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream, delivery_storage as resident_delivery_storage, execution_domain as resident_execution_domain, execution_work as resident_execution_work, protocol as resident_protocol, lifecycle_domain as resident_lifecycle_domain, record_domain as resident_record_domain, input_queue_domain as resident_input_queue_domain
from tests.support.resident_execution_test_support import resident_record  # noqa: F401

MID = 'msg_' + 'a' * 32
EID = 'execution-' + 'a' * 24


@pytest.fixture
def running(resident_record, monkeypatch):
    rid = resident_record['resident_id']
    repo = resident_conversation_stream.get_repository()
    repo.append_message(rid, {'message_id': MID, 'role': 'user', 'author_id': 'CASE-A',
        'created_at': '2026-10-16T00:00:00Z', 'content_parts': [{'type': 'text', 'text': 'quiet tool'}]})
    resident_execution_work.write(resident_record, {
        'execution_id': EID, 'user_message_id': MID, 'actor': 'CASE-A',
        'submitted_at': '2026-10-16T00:00:00Z', 'continuation_id': 'continuation-stop',
        'continuation_started_at': '2026-10-16T00:00:00Z', 'queue': [],
    })
    monkeypatch.setattr(lifecycle, 'notify_execution_binding', mock.Mock())
    monkeypatch.setattr(lifecycle, 'notify_execution_cancellation', mock.Mock())
    return resident_record, repo


def test_stop_commit_does_not_wait_for_conversation_or_workspace(running, monkeypatch):
    """停止输入时立即提交停止意图并返回回执，不等待对话锁也不加载 Workspace"""
    record, repo = running
    rid = record['resident_id']
    monkeypatch.setattr(lineage_data_residents, 'residents_from_rows', lambda *a, **k: pytest.fail('Workspace hydration on Stop'))
    monkeypatch.setattr(repo, 'current_projection', lambda *a, **k: pytest.fail('synchronous Stop snapshot'))
    held, release = threading.Event(), threading.Event()
    def slow_projection():
        with invariant_locks.resident_conversation_lock(rid):
            held.set()
            assert release.wait(5)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(slow_projection)
        assert held.wait(2)
        try:
            receipt = pool.submit(resident_protocol.cancel_resident_input, rid, 'CASE-A', MID).result(2)
            assert receipt['cancellation_requested'] and not receipt['backend_cancelled']
            assert receipt['input_state']['state'] == 'running'
            assert 'state' not in receipt and 'cursor' not in receipt
            assert resident_execution_work.read_control(rid)['state']['stop_requested_at']
            assert pub.pending_ids() == [rid]
            lifecycle.notify_execution_cancellation.assert_called_once_with(EID, 'CASE-A')
        finally:
            release.set()
        pending.result(2)


@pytest.mark.usefixtures('registered_execution_defaults')
def test_cancel_input_then_restart_waits_for_terminal_and_preserves_queue(running, monkeypatch):
    from tests.support.isa_test_support import reset_kernels, run
    from management_portal.society_service.resident import deferred_restart as resident_deferred_restart

    record, repo = running
    rid = record['resident_id']
    following_id = 'msg_' + 'b' * 32
    following = {'message_id': following_id, 'role': 'user', 'author_id': 'CASE-A',
                 'content_parts': [{'type': 'text', 'text': 'following input'}]}
    repo.accept_user_message(rid, following)
    repo.set_input_state(rid, following_id, 'queued')
    job = resident_execution_work.read(record)
    job['queue'] = [{'user_message_id': following_id, 'input_message': following,
                     'actor': 'CASE-A', 'effective_message': 'following input'}]
    resident_execution_work.write(record, job)
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda *_: True)

    reset_kernels()
    try:
        stopped = run('CancelInput', {'resident_id': rid, 'message_id': MID}, actor='CASE-A', key='stop-before-restart')
        assert stopped.status == 'committed', stopped.error
        assert stopped.result['cancellation_requested'] and not stopped.result['backend_cancelled']
        assert stopped.result['input_state']['state'] == 'running'
        lifecycle.notify_execution_cancellation.assert_called_once_with(EID, 'CASE-A')
        restarted = run('RestartSession', {'resident_id': rid, 'account_id': 'one'}, actor='CASE-A', key='restart-after-stop')
        assert restarted.status == 'committed', restarted.error
        assert restarted.result['phase'] == 'waiting_current_execution'
        current = resident_record_domain.find_resident(rid)
        assert resident_deferred_restart.advance(current) is False
        assert repo.input_state(rid, MID)['state'] == 'running'
        assert repo.input_state(rid, following_id)['state'] == 'queued'
        assert [item['user_message_id'] for item in resident_execution_work.read(current)['queue']] == [following_id]
        # Re-publishing a pending stop may wake the same execution again.
        assert all(call == mock.call(EID, 'CASE-A') for call in lifecycle.notify_execution_cancellation.call_args_list)

        # Supply the backend's terminal acknowledgement through the real owner.
        resident_execution_domain.apply_cancelled_continuation(rid, 'continuation-stop')
        assert repo.input_state(rid, MID)['state'] == 'cancelled'
        assert repo.input_state(rid, following_id)['state'] == 'queued'
        resident_deferred_restart.advance(resident_record_domain.find_resident(rid))
        current = resident_record_domain.find_resident(rid)
        assert current['session_restart']['restart_id'] == restarted.result['restart_id']
        assert current['session_restart']['status'] == 'completed'
        assert current['backend_route_id'] == 'one'
        current_job = resident_execution_work.read(current)
        assert following_id in [current_job.get('user_message_id'),
                                *(item['user_message_id'] for item in current_job.get('queue', []))]
        assert repo.input_state(rid, following_id)['state'] == 'queued'
    finally:
        reset_kernels()


def test_lost_wake_recovers_state_without_redelivery_and_keeps_newer_revision(running, monkeypatch):
    """停止通知丢失后由恢复流程补发状态，不重复投递，保留较新的状态版本"""
    record, repo = running
    rid = record['resident_id']
    monkeypatch.setattr(lifecycle, 'notify_execution_binding', mock.Mock(side_effect=RuntimeError('lost wake')))
    assert resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)['cancellation_requested']
    watch = mock.Mock()
    monkeypatch.setattr(lineage_message_events, 'wake_watchers', watch)
    publish = resident_execution_work.project_latest_conversation_state
    def publish_and_repeat(*args, **kwargs):
        publish(*args, **kwargs)
        resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    monkeypatch.setattr(resident_execution_work, 'project_latest_conversation_state', publish_and_repeat)
    pub.drain(rid)
    assert pub.pending_ids() == [rid]
    monkeypatch.setattr(resident_execution_work, 'project_latest_conversation_state', publish)
    pub.recover()
    assert pub.pending_ids() == []
    assert repo.current_projection(rid)['state']['work_state'] == 'stopping'
    assert repo.input_state(rid, MID)['state'] == 'running'
    watch.assert_not_called()


def test_exact_stop_rejects_replacement_and_preserves_first_intent(running):
    """停止请求保留第一次的发起者和时间，普通进度写入不清除，目标输入已被替换时被拒绝"""
    record, _ = running
    rid = record['resident_id']
    store = resident_catalog.get_catalog().state_store
    old = resident_execution_work.read(record)
    assert store.request_resident_execution_stop(rid, EID, MID, 'CASE-A', '2026-10-16T01:00:00Z')
    assert store.request_resident_execution_stop(rid, EID, MID, 'sample_admin', '2026-10-16T01:00:01Z')
    # An overlapping ordinary progress writer may not erase Stop.
    resident_execution_work.write(record, old)
    current = resident_execution_work.read(record)
    assert current['stop_requested_by'] == 'CASE-A'
    assert current['stop_requested_at'] == '2026-10-16T01:00:00Z'
    current.update(execution_id='execution-' + 'b' * 24, user_message_id='msg_' + 'b' * 32)
    current.pop('stop_requested_at'); current.pop('stop_requested_by')
    resident_execution_work.write(record, current)
    with pytest.raises(ValueError, match='active Resident input'):
        store.request_resident_execution_stop(rid, EID, MID, 'CASE-A', '2026-10-16T01:00:02Z')
    assert not resident_execution_work.read(record).get('stop_requested_at')


def test_cancelled_projection_releases_command_lock_before_terminal_io(running, monkeypatch):
    """处理已取消的执行时先释放命令锁再写终态，期间其他命令可进入

    :importance: P1"""
    record, repo = running
    rid = record['resident_id']
    resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    entered, release = threading.Event(), threading.Event()
    original = repo.set_input_state
    def slow_terminal(*args, **kwargs):
        if args[2] == 'cancelled':
            assert not invariant_locks._depths().get('resident:' + rid, 0)
            entered.set()
            assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, 'set_input_state', slow_terminal)
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda *a: True)
    def command():
        with resident_record_domain.state_lock(rid):
            return resident_execution_work.read_control(rid)['state']['user_message_id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        finalizer = pool.submit(resident_execution_domain.apply_cancelled_continuation, rid, 'continuation-stop')
        try:
            assert entered.wait(2)
            assert pool.submit(command).result(1) == MID
            assert repo.input_state(rid, MID)['state'] == 'running'
        finally:
            release.set()
        assert finalizer.result(3) is False
    assert repo.input_state(rid, MID)['state'] == 'cancelled'
    assert not resident_execution_work.read(record)
    assert repo.current_projection(rid)['state']['work_state'] == 'idle'


@pytest.mark.parametrize('replaced', ['execution', 'input', 'both'])
def test_stale_finalizer_does_not_clear_replacement(running, monkeypatch, replaced):
    """过期的取消收尾遇到执行或输入已被替换时，不清除新的执行记录"""
    record, repo = running
    rid = record['resident_id']
    append = resident_lifecycle_domain.append_conversation_message
    replacement = {
        'execution_id': 'execution-' + 'c' * 24 if replaced != 'input' else EID,
        'user_message_id': 'msg_' + 'c' * 32 if replaced != 'execution' else MID,
        'actor': 'CASE-A', 'submitted_at': '2026-10-16T01:00:00Z',
        'continuation_id': 'continuation-stop', 'queue': [],
    }
    after_replace = {}
    def append_then_replace(*args, **kwargs):
        result = append(*args, **kwargs)
        resident_execution_work.write(record, replacement)
        after_replace["old_state"] = repo.input_state(rid, MID)["state"]
        return result
    monkeypatch.setattr(resident_lifecycle_domain, 'append_conversation_message', append_then_replace)
    assert not resident_execution_domain.apply_cancelled_continuation(rid, 'continuation-stop')
    for key in ('execution_id', 'user_message_id'):
        assert resident_execution_work.read(record)[key] == replacement[key]
    # Releasing an unsubmitted execution settles its old input if both IDs changed.
    assert after_replace["old_state"] == ("cancelled" if replaced == "both" else "running")
    assert repo.input_state(rid, MID)["state"] == after_replace["old_state"]
    assert repo.input_state(rid, replacement["user_message_id"])["state"] == "running"


def test_stop_retains_visibility_and_self_stop_guards(running, monkeypatch):
    """不可见的 Resident 不能被停止，Resident 也不能停止自己正在执行的输入"""
    record, _ = running
    rid = record['resident_id']
    with monkeypatch.context() as scope:
        scope.setattr(resident_record_domain, '_resident_visible_to_actor', lambda *a: False)
        with pytest.raises((PermissionError, KeyError)):
            resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    monkeypatch.setenv('PORTAL_RESIDENT_ID', rid)
    monkeypatch.setenv('PORTAL_RESIDENT_EXECUTION_ID', EID)
    with pytest.raises(RuntimeError, match='不能停止自己'):
        resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    assert not resident_execution_work.read(record).get('stop_requested_at')


def test_failed_stop_publication_rolls_back_intent_and_emits_no_control(running, monkeypatch):
    """停止状态发布失败时撤销停止意图，不发出取消或绑定通知"""
    record, repo = running
    rid = record['resident_id']
    def reject_publication(*args):
        raise RuntimeError('outbox write failed')
    monkeypatch.setattr(resident_delivery_storage, 'enqueue_state', reject_publication)
    with pytest.raises(RuntimeError, match='outbox write failed'):
        resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    assert not resident_execution_work.read(record).get('stop_requested_at')
    assert pub.pending_ids() == []
    assert repo.input_state(rid, MID)['state'] == 'running'
    lifecycle.notify_execution_cancellation.assert_not_called()
    lifecycle.notify_execution_binding.assert_not_called()


def test_terminal_publication_retry_keeps_one_notice_and_does_not_clear_early(running, monkeypatch):
    """取消终态发布失败后重试只留一条停止提示，确认前不清除执行记录"""
    record, repo = running
    rid = record['resident_id']
    resident_protocol.cancel_resident_input(rid, 'CASE-A', MID)
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda *a: True)
    original = repo.set_input_state
    def fail_terminal(*args, **kwargs):
        if args[2] == 'cancelled':
            raise RuntimeError('terminal publication unavailable')
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, 'set_input_state', fail_terminal)
    with pytest.raises(RuntimeError, match='terminal publication unavailable'):
        resident_execution_domain.apply_cancelled_continuation(rid, 'continuation-stop')
    assert resident_execution_work.read(record)['execution_id'] == EID
    assert repo.input_state(rid, MID)['state'] == 'running'
    monkeypatch.setattr(repo, 'set_input_state', original)
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda *a: False)
    resident_execution_domain.apply_cancelled_continuation(rid, 'continuation-stop')
    pending_ack = resident_execution_work.read(record)
    assert pending_ack['execution_id'] == EID
    assert not pending_ack.get(resident_execution_work.CONVERSATION_PROJECTION_INTENTS)
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda *a: True)
    resident_execution_domain._finalize_applied_execution(rid, 'continuation-stop', pending_ack)
    notices = [message for message in repo.read_messages(rid)
               if message.get('reply_to_message_id') == MID and message.get('role') == 'system']
    assert len(notices) == 1
    assert repo.input_state(rid, MID)['state'] == 'cancelled'
    assert not resident_execution_work.read(record)


def test_quiesce_settles_undispatched_input_without_account(resident_record, monkeypatch):
    record = resident_record
    repo = resident_conversation_stream.get_repository()
    rid = record['resident_id']
    repo.accept_user_message(rid, {'message_id': MID, 'role': 'user', 'author_id': 'CASE-A',
                                   'content_parts': [{'type': 'text', 'text': 'pending duty'}]})
    resident_execution_work.write(record, {
        'execution_id': EID, 'user_message_id': MID, 'actor': 'CASE-A',
        'started_at': '2026-10-16T00:00:00Z',
    })
    repo.set_input_state(rid, MID, 'running')
    monkeypatch.setattr(resident_execution_domain, 'bind_before_execution',
                        lambda *_: pytest.fail('stopping before dispatch must not require an account'))
    receipt = resident_execution_domain.cancel_resident_execution_for_target(
        rid, 'CASE-A', MID, continue_queue=False)
    assert receipt['cancellation_requested']
    with resident_record_domain.state_lock(rid):
        prepared = resident_execution_domain._prepare_resident_continuation(record)
    assert prepared and prepared[0] == rid
    resident_execution_domain.run_resident_execution(*prepared)
    assert repo.input_state(rid, MID)['state'] == 'cancelled'
    assert not resident_execution_work.is_active(resident_execution_work.read(record))


def test_cancelled_finalizer_keeps_notice_already_in_chat(running, monkeypatch, caplog):
    """重放停止提示时保留旧正文，补全送达事件，并将输入置为已取消。"""
    record, repo = running
    rid = record["resident_id"]
    job = resident_execution_work.read(record)
    notice = resident_input_queue_domain.resident_execution_stopped_event("", job, backend_label="Original")
    # Simulate interruption between the AgentData write and the Conversation event.
    repo.agent_data.append_conversation_message(rid, notice, members=[], activated_at="")
    monkeypatch.setattr(resident_input_queue_domain, "acknowledge_execution", lambda *args: True)

    resident_execution_domain.apply_cancelled_continuation(rid, "continuation-stop")
    assert repo.input_state(rid, MID)["state"] == "cancelled"
    assert not resident_execution_work.read(record)
    assert repo.message(rid, notice["message_id"])["content_parts"] == notice["content_parts"]
    assert [m for m in repo.agent_data.displayed_chat_message_ids(rid) if m == notice["message_id"]] == [notice["message_id"]]
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and notice["message_id"] in r.getMessage()]
    assert len(warnings) == 1
    events = repo.events_after(rid, 0)["events"]
    assert sum(event.get("payload", {}).get("message", {}).get("message_id") == notice["message_id"]
               for event in events if event["event_type"] == "conversation.message.appended") == 1


def test_terminal_notice_replay_leaves_external_identity_strict(running, caplog):
    """相同终态提示静默重放，用户重投与普通消息投影的内容冲突仍返回给调用者。"""
    from management_portal.society_service.resident.message_contract import MessageIdentityConflict

    record, repo = running
    rid = record["resident_id"]
    notice = resident_input_queue_domain.resident_execution_stopped_event("", resident_execution_work.read(record))
    first = repo.append_terminal_notice(rid, notice)
    replay = repo.append_terminal_notice(rid, notice)
    assert replay["content_parts"] == first["content_parts"]
    assert not any(notice["message_id"] in r.getMessage() for r in caplog.records)

    with pytest.raises(MessageIdentityConflict):
        repo.append_message(rid, {**notice, "content_parts": [{"type": "text", "text": "changed"}]})
    with pytest.raises(MessageIdentityConflict):
        repo.append_terminal_notice(rid, {**notice, "message_id": MID})
    with pytest.raises(MessageIdentityConflict):
        repo.accept_user_message(rid, {**repo.message(rid, MID), "content_parts": [{"type": "text", "text": "edited"}]})


def test_historical_stop_intent_is_distinct_from_harness_and_provider_output(running):
    record, _ = running
    job = resident_execution_work.read(record)
    notice = resident_input_queue_domain.resident_execution_stopped_event("", job)
    intent = {"execution_id": job["execution_id"], "message": notice}
    classify = resident_input_queue_domain.is_terminal_notice_intent
    assert classify(intent)
    assert not classify({**intent, "terminal_notice": False})
    assert not classify({**intent, "message": {**notice, "harness_input": "instruction"}})
    assert not classify({**intent, "message": {**notice, "message_id": MID}})
    assert not classify({**intent, "message": {**notice, "role": "agent"}})


def test_failed_execution_replay_records_original_delivery_time(running, caplog):
    record, repo = running
    job = resident_execution_work.read(record)
    rid = record["resident_id"]
    write = resident_input_queue_domain.persist_failed_execution_message
    first = write(rid, job, "first failure", {}, failed_at="2026-10-16T01:00:00Z")
    replay = write(rid, job, "changed failure", {}, failed_at="2026-10-16T02:00:00Z")
    assert job["failure_message_persisted_at"] == first["created_at"]
    assert replay["content_parts"] == first["content_parts"]
    assert repo.message(rid, job["failure_message_id"])["created_at"] == first["created_at"]
    assert len([r for r in caplog.records if r.levelname == "WARNING" and first["message_id"] in r.getMessage()]) == 1


def test_unwritten_command_notice_propagates_storage_failure(running, monkeypatch):
    """首次写命令结果失败时返回存储错误，恢复后同一 ID 可以正常送达。"""
    record, repo = running
    rid = record["resident_id"]
    notice = resident_input_queue_domain.portal_command_message(
        {"title": "completed", "content": "done"}, "CASE-A", reply_to_message_id=MID,
    )
    with monkeypatch.context() as patch:
        patch.setattr(repo.agent_data, "append_conversation_message", mock.Mock(side_effect=OSError("write failed")))
        with pytest.raises(OSError, match="write failed"):
            repo.append_terminal_notice(rid, notice)
    assert repo.agent_data.chat_message(rid, notice["message_id"]) is None
    delivered = repo.append_terminal_notice(rid, notice)
    assert delivered["content_parts"] == notice["content_parts"]


def test_isolated_cancel_uses_actual_owner_before_chat_publication(running, monkeypatch):
    from management_portal.society_service.resident import input_scope

    record, repository = running
    rid = record["resident_id"]
    input_scope.register(resident_id=rid, message_id=MID, actor="CASE-A", profile={})
    monkeypatch.setattr(repository, "state_snapshots", lambda *_: pytest.fail("stale Chat projection"))
    receipt = resident_protocol.cancel_resident_input(rid, "CASE-A", MID)
    assert set(receipt) == {"resident_id", "message_id", "input_state"}
    assert resident_execution_work.read_control(rid)["state"]["stop_requested_at"]
    lifecycle.notify_execution_cancellation.assert_called_once_with(EID, "CASE-A")


def test_stop_and_clear_cannot_follow_a_retry_of_the_same_input(running, monkeypatch):
    record, _ = running
    rid = record["resident_id"]
    newer = resident_execution_work.read(record)
    older = {**newer, "execution_id": "execution-" + "0" * 24}
    monkeypatch.setattr(resident_execution_work, "read_control", lambda _: {"state": older})
    with pytest.raises(ValueError, match="active Resident input"):
        resident_execution_domain.cancel_resident_execution_for_target(rid, "CASE-A", MID, continue_queue=False)
    assert resident_execution_work.read(record) == newer
    lifecycle.notify_execution_cancellation.assert_not_called()
