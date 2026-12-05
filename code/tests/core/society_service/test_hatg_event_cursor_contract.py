"""WatchConversationEvents: the returned cursor resumes a Resident's event stream without loss.

:module: lineage.hatg
"""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from management_portal.society_service.resident import handoff as resident_handoff
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, protocol as resident_protocol, record_domain as resident_record_domain
from management_portal.society_service.isa import conversation
from management_portal.society_service.state_store import LineageDataStore
from tests.support.conversation_projection_authority_test_support import RESIDENT, _repository


class Drained(Exception):
    """The stream found no new events and would wait for more."""


@pytest.fixture()
def event_stream(tmp_path, monkeypatch):
    holder = {'repository': _repository(tmp_path)}
    monkeypatch.setattr(resident_conversation_stream, 'get_repository', lambda: holder['repository'])
    monkeypatch.setattr(resident_record_domain, 'resolve_resident_runtime_target',
                        lambda *_args, **_kwargs: SimpleNamespace(resident_id=RESIDENT, record={"resident_id": RESIDENT}))

    monkeypatch.setattr(resident_record_domain, "resolve_resident_admission_target",
                        resident_record_domain.resolve_resident_runtime_target)

    monkeypatch.setattr(resident_record_domain, "find_resident", lambda rid: {"resident_id": rid})

    def idle(*_args, **_kwargs):
        raise Drained()

    monkeypatch.setattr(conversation.conversation_tail.ConversationTail, 'wait', idle)
    return holder


def append_events(repository, start, end):
    for number in range(start, end + 1):
        repository.append_message(RESIDENT, {
            'message_id': f'message_cursor_{number}',
            'role': 'agent',
            'content_parts': [{'type': 'text', 'text': f'fixture event {number}'}],
            'created_at': '2026-09-12T00:00:00Z',
        })


def stream(after_cursor, limit=2):
    arguments = {'resident_id': RESIDENT, 'after_cursor': after_cursor, 'limit': limit}
    return conversation.watch_conversation_events(SimpleNamespace(argument=arguments.get, caller=RESIDENT))


def watch(after_cursor, limit=2):
    """The next batch of the stream, or [] when it would wait."""

    try:
        return next(stream(after_cursor, limit))
    except Drained:
        return []


def drain(cursor=0, limit=2):
    collected = []
    batches = stream(cursor, limit)
    for _attempt in range(20):
        try:
            batch = next(batches)
        except Drained:
            return cursor, collected
        assert [item['cursor'] for item in batch[:-1]] == [item['event']['cursor'] for item in batch[:-1]]
        collected.extend(item['cursor'] for item in batch[:-1])
        cursor = batch[-1]['cursor']
    pytest.fail('bounded fixture did not reach its stream end')


def test_the_stream_drains_limited_batches_without_loss(event_stream):
    """WatchConversationEvents 按 limit 分批读完所有事件，无新事件时返回原游标"""
    append_events(event_stream['repository'], 1, 7)
    first = watch(0)
    assert [item['cursor'] for item in first[:-1]] == [1, 2]
    assert first[-1] == {'cursor': 2, 'high_watermark': 7}
    cursor, received = drain()
    assert received == list(range(1, 8))
    assert cursor == 7
    for _poll in range(2):
        assert watch(cursor) == [{'cursor': cursor, 'high_watermark': cursor}]


def test_reconnect_resumes_using_only_the_last_cursor(event_stream, tmp_path):
    """重连后只凭上次保存的游标即可从断点继续读取事件"""
    append_events(event_stream['repository'], 1, 5)
    checkpoint = tmp_path / 'resume-cursor.txt'
    checkpoint.write_text(str(watch(0)[-1]['cursor']))
    event_stream['repository'] = resident_conversation_stream.ResidentConversationRepository(
        LineageDataStore(), AgentDataStore(),
    )
    cursor, received = drain(int(checkpoint.read_text()))
    assert received == [3, 4, 5]
    assert cursor == 5


def test_concurrent_append_is_read_in_order_without_cursor_loss(event_stream):
    """读取期间并发追加的事件按顺序读到，游标不丢失"""
    repository = event_stream['repository']
    append_events(repository, 1, 4)
    first = watch(0)
    received = [item['cursor'] for item in first[:-1]]
    with ThreadPoolExecutor(max_workers=1) as executor:
        appended = executor.submit(append_events, repository, 5, 9)
        cursor, next_events = drain(first[-1]['cursor'])
        received.extend(next_events)
        appended.result(timeout=10)
    cursor, next_events = drain(cursor)
    received.extend(next_events)
    assert received == list(range(1, 10))
    assert cursor == 9


def test_an_empty_poll_keeps_the_checkpoint_for_a_later_append(event_stream):
    """空轮询保留游标，之后追加的事件从该游标继续读到"""
    repository = event_stream['repository']
    append_events(repository, 1, 2)
    cursor = watch(0)[-1]['cursor']
    assert watch(cursor) == [{'cursor': cursor, 'high_watermark': cursor}]
    append_events(repository, 3, 3)
    assert [item['cursor'] for item in watch(cursor)[:-1]] == [3]


def test_a_cursor_ahead_of_the_log_asks_for_a_snapshot(event_stream):
    """游标超前于事件日志时发 snapshot_required 并回到当前高水位，而不是一直等待"""
    append_events(event_stream['repository'], 1, 3)
    assert watch(99) == [{'cursor': 3, 'high_watermark': 3, 'snapshot_required': True}]
    assert watch(3) == [{'cursor': 3, 'high_watermark': 3}]


def test_internal_high_watermark_and_invocation_backlog_stay_compatible(event_stream):
    """超过 500 条积压事件时内部读取的高水位与交接分页读取保持一致"""
    repository = event_stream['repository']
    append_events(repository, 1, 503)
    internal = resident_protocol.get_resident_events(RESIDENT, RESIDENT, 0, limit=500)
    assert internal['cursor'] == 503
    assert len(internal['events']) == 500
    assert repository.snapshot(RESIDENT)['cursor'] == 503
    cursor, events, gap = resident_handoff._events_after(
        SimpleNamespace(get_resident_events=resident_protocol.get_resident_events),
        actor=RESIDENT, resident_id=RESIDENT, cursor=0,
    )
    assert gap is False
    assert cursor == 503
    assert [event['cursor'] for event in events] == list(range(1, 504))



def test_state_events_share_action_checks_only_within_one_batch(monkeypatch):
    record = {"resident_id": RESIDENT, "personal_owner_id": "owner", "backend": "codex"}
    checked = []
    viewer = True
    may_stop = True

    def visible(resident_id, actor, *, require_visible):
        assert require_visible and resident_id == RESIDENT
        if not viewer:
            raise KeyError("resident not found")
        return SimpleNamespace(resident_id=RESIDENT, record=record)

    def can_manage(record, actor, *, operation="manage"):
        checked.append(operation)
        return may_stop if operation == "CancelInput" else True

    def events_after(resident_id, cursor, *, limit):
        states = ({"active_message_id": ""}, {"active_message_id": "running"})
        return {"cursor": cursor + 2, "events": [
            {"event_type": resident_protocol.resident_conversation_records.STATE_CHANGED,
             "payload": {"state": state}} for state in states
        ]}

    monkeypatch.setattr(resident_record_domain, "resolve_resident_runtime_target", visible)
    monkeypatch.setattr(resident_protocol.resident_access, "can_manage_resident", can_manage)
    monkeypatch.setattr(resident_protocol.family_facade, "is_facade", lambda _: False)
    monkeypatch.setattr(resident_protocol.resident_execution_gate, "project_state_sequence",
                        lambda _rid, states, **kwargs: list(states))
    monkeypatch.setattr(resident_conversation_stream, "get_repository",
                        lambda: SimpleNamespace(events_after=events_after))

    def buttons(cursor):
        batch = resident_protocol.get_resident_events(RESIDENT, "owner", cursor)
        return [event["payload"]["controls"]["can_stop"] for event in batch["events"]]

    assert buttons(0) == [False, True]
    assert checked == ["manage", "CancelInput"]
    may_stop = False
    assert buttons(2) == [False, False]
    assert checked == ["manage", "CancelInput"] * 2
    viewer = False
    with pytest.raises(KeyError, match="resident not found"):
        buttons(4)
    assert checked == ["manage", "CancelInput"] * 2


def test_live_watchers_share_events_but_filter_before_each_delivery(event_stream, monkeypatch):
    """Two live viewers share the relay batch and a revoked reader cannot see its payload."""
    tail = conversation.conversation_tail.subscribe(RESIDENT)
    monkeypatch.setattr(tail, "wait", lambda *_: None)
    monkeypatch.setattr(resident_protocol.resident_input_scope, "permits", lambda *args: True)
    denied = set()

    def visible(rid, actor, **kwargs):
        if actor in denied:
            raise PermissionError("expired")
        return SimpleNamespace(record={"resident_id": rid}, resident_id=rid)

    monkeypatch.setattr(resident_record_domain, "resolve_resident_admission_target", visible)
    arguments = {"resident_id": RESIDENT, "input_message_id": "only-mine"}
    scoped = conversation.watch_conversation_events(SimpleNamespace(argument=arguments.get, caller="scoped"))
    full = stream(0)
    assert next(scoped) == next(full) == [{"cursor": 0, "high_watermark": 0}]
    monkeypatch.setattr(event_stream['repository'], "events_after", lambda *_a, **_k: pytest.fail("duplicate log read"))
    event = {"resident_id": RESIDENT, "cursor": 1, "event_type": "message", "payload": {"message": {"message_id": "other"}}}
    conversation.conversation_tail.publish(event)
    assert next(scoped)[0]["event"]["payload_omitted"]
    assert next(full)[0]["event"]["payload"] == event["payload"]
    conversation.conversation_tail.relay_scanned()
    assert next(full) == [{"cursor": 1, "high_watermark": 1}]
    denied.add(RESIDENT)
    conversation.conversation_tail.publish({**event, "cursor": 2})
    with pytest.raises(PermissionError):
        next(full)


def test_conversation_settings_migration_preserves_cursor_and_retries(event_stream):
    """An old schema can be previewed and backfilled, then configuration writes maintain the projection."""
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from scripts.migrations.conversation_settings import migrate
    from management_portal.society_service.resident import conversation_settings

    database = event_stream["repository"].state_store.database
    with psycopg.connect(database.dsn, row_factory=dict_row) as db:
        db.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(database.schema)))
        for table, name in (("residents", "identity"), ("resident_execution_configuration", "configuration"),
                            ("resident_execution_configuration", "registration")):
            db.execute(sql.SQL("DROP TRIGGER {} ON {}").format(
                sql.Identifier("conversation_settings_" + name), sql.Identifier(table)))
        db.execute("ALTER TABLE conversation_states DROP COLUMN runtime_settings_json")
        db.execute("INSERT INTO conversation_states(resident_id,cursor) VALUES(%s,7)", (RESIDENT,))
        db.execute("INSERT INTO resident_execution_configuration(resident_id,execution_settings_json) "
                   """VALUES(%s,'{"reasoning_effort":"high"}')""", (RESIDENT,))
        assert migrate(db, apply=False)["settings_to_project"] >= 1
        assert migrate(db, apply=True)["settings_to_project"] >= 1
        assert migrate(db, apply=True)["settings_to_project"] == 0
        def projected():
            row = db.execute("SELECT * FROM conversation_states WHERE resident_id=%s", (RESIDENT,)).fetchone()
            assert row["cursor"] == 7
            return conversation_settings.runtime_settings(row)
        assert projected()["reasoning_effort"] == "high"
        db.execute("""UPDATE resident_execution_configuration SET execution_settings_json='{"reasoning_effort":"low"}'
                      WHERE resident_id=%s""", (RESIDENT,))
        assert projected()["reasoning_effort"] == "low"
        db.rollback()


def test_relay_page_retains_the_durable_backlog_watermark():
    tail = conversation.conversation_tail.ConversationTail()
    tail.verified(5, tail.identity_revision)
    tail.publish({"cursor": 2})
    assert tail.batch(1, 2) == {"cursor": 5, "events": [{"cursor": 2}]}
    assert tail.batch(2, 2) is None
