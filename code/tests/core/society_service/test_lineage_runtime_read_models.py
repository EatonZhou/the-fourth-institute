"""
:module: lineage.service
:aspects: functional, behavior
"""
from __future__ import annotations
from tests.support import society_publication_test_support as pub

import copy
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from management_portal.execution.service import ExecutionService
from management_portal.society_service.resident.conversation_event_relay import ResidentConversationEventRelay
from management_portal.society_service.state_store import LINEAGE_DATA_SCHEMA, LineageDataStore
from tests.support.database_test_support import guard_queries
from tests.support.conversation_projection_authority_test_support import RESIDENT, _message, _repository, conversation_repository


@pytest.mark.parametrize('outcome', ['failed', 'cancelled', 'completed'])
def test_terminal_round_replaces_an_orphaned_running_input_without_overriding_requeue(conversation_repository, tmp_path, monkeypatch, outcome):
    """终态轮次恢复输入状态并保护重新入队

    准备阶段失败、取消和完成均从归档轮次恢复；状态筛选、通知和迟到投影一致，同一时钟刻度的重试不被旧终态覆盖。

    :module: execution.persistence
    :aspects: functional
    """
    repository = conversation_repository(tmp_path)
    store = repository.state_store
    message_id = 'message-preparation-failed'
    repository.set_input_state(RESIDENT, message_id, 'running', updated_at='2026-10-10T00:00:00Z')
    # Interrupt foreground delivery after the archive and its task have committed.
    with monkeypatch.context() as patch:
        deferred = []
        def stop_delivery(kind, task_id, handler):
            assert kind == pub.tasks.DELIVERY
            deferred.append(task_id)
            return False
        patch.setattr(pub.tasks, 'run_inline', stop_delivery)
        store.put_resident_execution_record(RESIDENT, {
            'execution_id': 'job-preparation', 'actor': 'CASE-A', 'user_message_id': message_id,
            'outcome': outcome, 'finished_at': '2026-10-10T00:00:01Z', 'error': 'preparation failed',
        })
    assert deferred == [row['task_id'] for row in pub.active(pub.tasks.DELIVERY, RESIDENT)]
    assert repository.input_state(RESIDENT, message_id)['state'] == 'running'
    assert RESIDENT in pub.pending_ids()
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise RuntimeError("interrupted state writer")
        patch.setattr(repository, "publish_archived_input_state", unavailable)
        with pytest.raises(RuntimeError, match="interrupted"):
            pub.drain(RESIDENT)
    assert RESIDENT in pub.pending_ids()
    pub.drain(RESIDENT)
    assert RESIDENT not in pub.pending_ids()
    state = repository.input_state(RESIDENT, message_id)
    assert state['state'] == outcome
    if outcome == 'failed':
        assert state['error']['message'] == 'preparation failed'
    assert repository.input_states(RESIDENT)[0]['state'] == outcome
    assert repository.state_snapshots([RESIDENT])[RESIDENT]['latest_input_state']['state'] == outcome
    assert repository.input_states(RESIDENT, states=[outcome], limit=1)[0]['state'] == outcome
    assert repository.input_states(RESIDENT, states=['running', 'queued']) == []
    if outcome != 'completed':
        assert repository.latest_notifiable_input_states_for_messages({RESIDENT: [message_id]})[RESIDENT]['state'] == outcome
    assert repository.set_input_state(RESIDENT, message_id, 'running')['state'] == outcome
    repository.publish_archived_input_state(RESIDENT, message_id)
    with store.database.read() as connection:
        assert connection.execute('SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s',
                                  (RESIDENT, message_id)).fetchone()['state'] == outcome
    # A requeue in the receipt's clock tick must still supersede that round.
    monkeypatch.setattr('management_portal.society_service.resident.conversation_inputs.utc_now',
                        lambda: '2026-10-10T00:00:01Z')
    assert repository.reopen_input(RESIDENT, message_id)['state'] == 'queued'
    repository.publish_archived_input_state(RESIDENT, message_id)
    assert repository.input_state(RESIDENT, message_id)['state'] == 'queued'
    # A current active round also wins when timestamps are equal/coarse.
    store.put_resident_execution_record(RESIDENT, {
        'execution_id': 'job-requeued', 'actor': 'CASE-A', 'user_message_id': message_id,
    })
    repository.set_input_state(RESIDENT, message_id, 'running', updated_at='2026-10-10T00:00:00Z')
    assert repository.input_state(RESIDENT, message_id)['state'] == 'running'


def test_control_reads_exclude_contents_and_follow_external_writes(tmp_path):
    """控制读模型排除正文并反映外部提交

    控制读模型排除大消息与执行请求正文，外部提交及时可见，事务回滚不泄漏状态。
    """
    repository = _repository(tmp_path)
    store = repository.state_store
    from management_portal.execution.contracts import ExecutionRequest
    prepared = ExecutionRequest(execution_id='execution-' + 'a' * 24, agent_id=RESIDENT, actor="CASE-A",
                                provider="codex", service_type="agent_session", operation="turn",
                                prompt="opaque").to_payload()
    job = { 'execution_id': prepared['execution_id'], 'actor': 'CASE-A',
           'message': 'large' * 800_000, 'actual_sent_prompt': 'large' * 800_000,
           'execution_request': prepared,
           'queue': [{'user_message_id': 'queued', 'message': 'large' * 100_000}], "submitted_at": "2026-10-14T00:00:00Z"}
    store.put_resident_execution_record(RESIDENT, job)
    with store.database.read() as connection:
        assert connection.execute('SELECT length(progress_json::text) FROM resident_execution_work').fetchone()[0] < 300
    control = store.resident_execution_control(RESIDENT)
    assert {key:control['state'][key] for key in ('execution_id','actor','queue','submitted_at')} == {
         'execution_id': prepared['execution_id'], 'actor': 'CASE-A', 'queue': [{'user_message_id': 'queued'}], "submitted_at": "2026-10-14T00:00:00Z"}
    assert not set(control['state']) & {'message','actual_sent_prompt','execution_request'}
    assert all(store.resident_execution_record(RESIDENT)[key] == value for key,value in job.items())
    assert store.resident_execution_revision(RESIDENT) == control['revision']
    external = LineageDataStore()
    job['stop_requested_at'] = 'now'
    external.database.write(lambda connection: connection.execute(
        "UPDATE resident_execution_work SET revision=nextval('resident_execution_revision'), progress_json=(progress_json::jsonb || %s::jsonb) WHERE resident_id=%s",
        (json.dumps({'stop_requested_at':'now'}), RESIDENT),
    ))
    assert store.resident_execution_control(RESIDENT)['state']['stop_requested_at'] == 'now'
    with pytest.raises(RuntimeError), store.database.transaction() as connection:
        connection.execute('DELETE FROM resident_execution_work WHERE resident_id=%s', (RESIDENT,))
        assert store.resident_execution_control(RESIDENT)['revision'] == 0
        raise RuntimeError('rollback')
    assert store.resident_execution_control(RESIDENT)['state']['stop_requested_at'] == 'now'


def test_lineage_data_health_reports_its_schema_without_reading_table_sizes(monkeypatch):
    store = LineageDataStore()
    assert store.health() == {"schema": LINEAGE_DATA_SCHEMA, "database": store.database.display_name}


def test_retired_arrival_leaves_history_and_later_routing_retries_intact(conversation_repository, tmp_path):
    from management_portal.society_service.resident.conversation_records import INPUT_STATE_CHANGED

    repository = conversation_repository(tmp_path)
    message_id = "old-input"

    def record(state, second, **extra):
        event = repository.state_store.database.write(lambda connection: repository.events.record_event(
            connection, RESIDENT, INPUT_STATE_CHANGED,
            {"input_state": {"message_id": message_id, "state": state,
                             "updated_at": f"2026-10-10T00:00:{second:02d}Z"}, **extra}, subject_id=message_id,
        ))
        return event["cursor"]

    def cursors(*, routing):
        return [event["cursor"] for event in repository.events_after(RESIDENT, 0, arrivals_only=routing)["events"]]

    first = record("queued", 0)
    assert repository.retire_missing_arrival(RESIDENT, message_id, first, payload_message_id=message_id) == (None, True)
    assert cursors(routing=True) == []
    cancelled = record("cancelled", 1)
    retry = record("queued", 2, routing_retry=True)
    assert repository.retire_missing_arrival(RESIDENT, message_id, first, payload_message_id=message_id) == (None, False)
    assert cursors(routing=True) == [cancelled, retry]
    assert cursors(routing=False) == [first, cancelled, retry]


def test_relay_uses_committed_sequence_and_never_reuses_deleted_tail(conversation_repository, tmp_path):
    """事件中继保持已提交序号且不复用删除尾部

    投递序号保持单调，删除历史尾部不复用序号，回滚事件不对外可见。
    """
    repository = conversation_repository(tmp_path)
    relay = ResidentConversationEventRelay(repository.state_store, SimpleNamespace(publish=lambda *args: None), batch_size=1)
    assert relay._latest_sequence() == 0
    repository.append_message(RESIDENT, _message('message-one', 'one', '2026-09-14T00:00:00Z'))
    first = relay._events_after(0)
    assert len(first) == 1 and first[0][1]['cursor'] == 1
    repository.state_store.database.write(lambda connection: connection.execute('DELETE FROM conversation_events'))
    assert relay._events_after(0) == []
    repository.append_message(RESIDENT, _message('message-two', 'two', '2026-09-14T00:00:01Z'))
    second = relay._events_after(first[0][0])
    assert len(second) == 1 and second[0][0] > first[0][0]
    assert second[0][1]['cursor'] == 2
    relay._remember(*second[0])
    with pytest.raises(RuntimeError), repository.state_store.database.transaction() as connection:
        repository.events.record_event(connection, RESIDENT, 'resident.state.changed', {'state': {}})
        raise RuntimeError('rollback')
    assert relay._events_after(second[0][0]) == []




def test_control_projection_skips_discarded_payloads_and_isolates_retained_fields():
    from management_portal.society_service.runtime_read_models import (
        execution_control_state,
    )

    class Payload:
        def __deepcopy__(self, memo):
            raise AssertionError("discarded content was copied")

    raw = {"execution_request": Payload(), "state": {"count": 1}, "queue": [{
        "message": Payload(), "metadata": {"count": 1},
        "input_message": {"content_parts": [{"type": "text", "text": "preview"}]},
    }]}
    control = execution_control_state(raw)
    assert control["queue"][0]["conversation_queue_preview"]["content_preview"] == "preview"
    control["state"]["count"] = control["queue"][0]["metadata"]["count"] = 2
    assert raw["state"]["count"] == raw["queue"][0]["metadata"]["count"] == 1


def test_control_queue_keeps_bounded_preview_but_chat_restores_full_message_body(tmp_path):
    """控制态预览有界，但 Chat 队列返回完整正文及附件

    轻量控制队列去除完整正文；面向用户的队列按原消息读取，不把预览作为正文。
    """
    from management_portal.society_service.resident.execution_work import _conversation_queue_item

    repository = _repository(tmp_path)
    queued = {'user_message_id': 'queued', 'input_message': {
        'author_id': 'CASE-A', 'created_at': 'now',
        'content_parts': [
            {'type': 'file', 'name': 'paper.pdf', 'source': '/uploads/paper.pdf', 'source_type': 'local_path'},
            {'type': 'text', 'text': 'hello ' * 100_000 + '完整末尾🙂'},
            {
                'type': 'image',
                'source_type': 'local_path',
                'source': '/test-instance/data/uploads/resident_chat_images/CASE-A/queue.png',
                'name': 'queue.png',
            },
        ],
    }}
    queued['enqueued_at'] = 'now'
    message = _message('queued', '', '2026-09-14T00:00:00Z')
    message['author_id'] = 'CASE-A'
    message['content_parts'] = copy.deepcopy(queued['input_message']['content_parts'])
    repository.append_message(RESIDENT, message)
    repository.state_store.put_resident_execution_record(RESIDENT, {'execution_id': 'job', 'actor': 'CASE-A', 'queue': [queued]})
    projected = repository.state_store.resident_execution_control(RESIDENT)['state']['queue'][0]
    assert 'input_message' not in projected
    assert len(json.dumps(projected)) < 1500
    assert projected['conversation_queue_preview']['media_parts'][-1]['type'] == 'image'
    public = _conversation_queue_item(repository, RESIDENT, projected)
    assert public == _conversation_queue_item(repository, RESIDENT, queued)
    assert public['content_parts'] == queued['input_message']['content_parts']
    assert public['content_preview'] == queued['input_message']['content_parts'][1]['text']


def test_relay_signals_only_committed_settings_without_broadcasting_contents(conversation_repository, tmp_path):
    repository = conversation_repository(tmp_path)
    sent = []
    relay = ResidentConversationEventRelay(repository.state_store, SimpleNamespace(
        publish=lambda subject, payload: sent.append((subject, payload)),
    ))
    repository.append_message(RESIDENT, _message('message-1', 'ordinary', '2026-09-14T00:00:00Z'))
    repository.execution_settings_changed(RESIDENT, {"model": "new-model"})
    for event in repository.events_after(RESIDENT, 0)["events"]:
        relay._publish(event)
    prefix = f"portal.resident.changed.{RESIDENT}."
    assert [payload for subject, payload in sent if subject == prefix + "runtime_settings"] == [{"kind": "changed"}]
    assert [payload["event"]["event_type"] for subject, payload in sent if subject == prefix + "conversation"] == [
        "conversation.message.appended", "resident.runtime_settings.changed",
    ]


def test_relay_retries_failed_publish_without_skipping_events(conversation_repository, tmp_path):
    """事件中继发布失败重试且不跳过事件

    发布失败后重试同一事件，成功计数只记录实际成功投递。
    """
    import threading

    repository = conversation_repository(tmp_path)
    succeeded = threading.Event()
    attempts = []

    def publish(subject, payload):
        attempts.append(payload['event']['cursor'])
        if len(attempts) == 1:
            raise RuntimeError('temporary transport failure')
        succeeded.set()

    relay = ResidentConversationEventRelay(repository.state_store, SimpleNamespace(publish=publish), poll_seconds=0.01)
    relay.start()
    try:
        repository.append_message(RESIDENT, _message('message-retry', 'retry', '2026-09-14T00:00:00Z'))
        assert succeeded.wait(2)
    finally:
        relay.stop()
    assert attempts == [1, 1]
    assert relay.health()['published_count'] == 1


def test_idle_relay_reads_indexed_tail_without_scanning_conversation_states(tmp_path, monkeypatch):
    """空闲事件中继通过索引读取尾部

    空闲中继不扫描会话状态，尾部查询使用索引且不发生全表扫描或临时排序。
    """
    repository = _repository(tmp_path)
    relay = ResidentConversationEventRelay(repository.state_store, SimpleNamespace(publish=lambda *args: None))
    statements = []
    original_read = repository.state_store.database.read

    @contextmanager
    def traced_read():
        with original_read() as connection:
            yield guard_queries(connection, statements=statements)

    monkeypatch.setattr(repository.state_store.database, 'read', traced_read)
    assert relay._events_after(0) == []
    assert not any('conversation_states' in statement for statement in statements)
    assert any('revision' in statement and 'scope=any' in statement for statement in statements)
    assert not any('payload_json' in statement for statement in statements)
    from management_common.state import changes
    with original_read() as connection:
        index = connection.execute("SELECT indexdef FROM pg_indexes WHERE schemaname=%s AND indexname='changes_since'",
                                   (changes.schema(),)).fetchone()
    assert "(stream, scope, revision)" in index["indexdef"]


@pytest.mark.parametrize('retry_first', [False, True])
def test_execution_wait_projects_only_changes_but_keeps_stop_checks_and_event_order(retry_first):
    """执行等待抑制重复投影并保留取消检查及事件顺序

    仅投影变化或重试未确认快照，每轮仍检查取消，并保持事件与快照顺序。

    :module: operations.runtime
    """
    running = {'status': 'running', 'scheduler': {'updated_at': 'same'}, 'events': []}
    event = {'sequence': 1, 'type': 'output'}
    finished = {'status': 'completed', 'result': {'status': 'completed'}, 'events': []}
    snapshots = iter([running, running, running, {**running, 'events': [event]}, finished])
    requests, callbacks, checks = [], [], []

    def request(method, payload, **kwargs):
        requests.append(payload)
        return copy.deepcopy(next(snapshots))

    def project(snapshot):
        callbacks.append(('snapshot', snapshot['status']))
        return not (retry_first and len(callbacks) == 1)

    service = ExecutionService.__new__(ExecutionService)
    service.client = SimpleNamespace(request=request)
    assert service.wait('execution', actor='CASE-A', cancellation_requested=lambda: checks.append(True) or False,
                        on_events=lambda events: callbacks.append(('event', events[0]['sequence'])),
                        on_snapshot=project) == finished
    assert len(checks) == 5
    assert all(request['timeout_seconds'] <= 0.25 for request in requests)
    assert callbacks == ([('snapshot', 'running')] * (2 if retry_first else 1)
                         + [('event', 1), ('snapshot', 'running'), ('snapshot', 'completed')])
