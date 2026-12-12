"""Resident 工作状态与最近输入的批量读取。

:module: resident.conversation
:aspects: functional, performance
:design: decision_c524c775e0be, decision_2a3ff353165c
"""
from contextlib import contextmanager
from functools import partial

from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
from management_portal.society_service.state_store import LineageDataStore
from tests.support.conversation_projection_authority_test_support import _create_resident
from tests.support.database_test_support import QueryGuard


def _population(size):
    repository = ResidentConversationRepository(LineageDataStore(), None)
    ids = [f"resident_{index:012x}" for index in range(1, size + 1)]
    with repository.state_store.database.transaction() as connection:
        for rid in ids:
            _create_resident(connection, rid)
        connection.execute(
            "INSERT INTO conversation_states (resident_id, cursor) "
            "SELECT id, 17 FROM unnest(%s::text[]) AS id", (ids,),
        )
        connection.execute(
            "INSERT INTO conversation_input_states (resident_id, message_id, state, updated_at) "
            "SELECT id, 'msg_' || kind, kind, '2026-09-01T00:00:00Z' "
            "FROM unnest(%s::text[]) AS id CROSS JOIN "
            "unnest(ARRAY['running','queued','completed','cancelled','failed']) AS kind", (ids,),
        )
    return repository, ids


def test_state_batch_limits_rows_and_uses_one_read_scope(monkeypatch):
    """同批只返回每人最新的一项，合并工作与输入读取，保留请求顺序与空记录。"""
    repository, ids = _population(12)
    database = repository.state_store.database
    empty, missing = "resident_aaaaaaaaaaaa", "resident_bbbbbbbbbbbb"
    with database.transaction() as connection:
        _create_resident(connection, empty)
        connection.execute("UPDATE residents SET intake_open = FALSE WHERE resident_id = %s", (ids[0],))
        connection.execute(
            "INSERT INTO resident_mailbox (resident_id, message_id, place, position, accepted_at, updated_at, message_json) "
            "VALUES (%s, 'msg_queued', 'queue', 1, now(), now(), '{}')", (ids[0],),
        )
    reads, row_counts = [], []

    class CountRows(QueryGuard):
        def execute(self, *args, **kwargs):
            cursor = super().execute(*args, **kwargs)
            row_counts.append(cursor.rowcount)
            return cursor

    @contextmanager
    def measure(read):
        reads.append(read)
        with read() as connection:
            yield CountRows(connection)

    with monkeypatch.context() as patch:
        for name in ("read", "read_transaction"):
            patch.setattr(database, name, partial(measure, getattr(database, name)))
        batch = repository.state_snapshots([empty, *reversed(ids), missing, ids[0]])
    assert list(batch) == [empty, *reversed(ids)]
    assert batch[empty]["cursor"] == 0 and batch[empty]["latest_input_state"] == {}
    assert batch[ids[0]]["state"] == {
        "work_state": "queued", "active_message_id": "", "queued_count": 1, "intake_state": "closed",
    }
    for rid in ids:
        assert batch[rid]["cursor"] == 17
        assert batch[rid]["latest_input_state"] == {
            "state": "running", "message_id": "msg_running", "updated_at": "2026-09-01T00:00:00Z",
        }
    assert len(reads) == 1
    assert len(row_counts) <= 3
    assert sum(row_counts) <= len(batch) + 1  # One queued message in addition to live identities.


def test_latest_input_uses_database_time_and_updates_between_batches():
    """同一秒内的较新输入优先，后续读取采用当前游标、队列和接单状态。"""
    repository, (rid,) = _population(1)
    assert repository.state_snapshots([rid])[rid]["latest_input_state"]["state"] == "running"
    with repository.state_store.database.transaction() as connection:
        connection.execute("UPDATE conversation_states SET cursor = 18 WHERE resident_id = %s", (rid,))
        connection.execute("UPDATE residents SET intake_open = FALSE WHERE resident_id = %s", (rid,))
        connection.execute(
            "INSERT INTO conversation_input_states (resident_id, message_id, state, updated_at) "
            "VALUES (%s, 'new_a', 'failed', '2026-09-01T00:00:00.001Z'),"
            "(%s, 'new_b', 'failed', '2026-09-01T00:00:00.001Z')", (rid, rid),
        )
    updated = repository.state_snapshots([rid])[rid]
    assert updated["latest_input_state"] == {
        "message_id": "new_b", "state": "failed", "updated_at": "2026-09-01T00:00:00.001000Z",
    }
    assert updated["cursor"] == 18
    assert updated["state"]["intake_state"] == "closed"
    assert updated["state"] == repository.states([rid])[rid]
