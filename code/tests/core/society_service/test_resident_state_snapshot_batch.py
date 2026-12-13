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


def test_mailbox_conversation_metadata(tmp_path, monkeypatch):
    """计数、签名、活动与摘要只需信封元数据，保留成员范围和不同的过滤条件。"""
    import hashlib
    from management_common.canonical_json import canonical_json
    from tests.support.conversation_projection_authority_test_support import _message, _repository, RESIDENT

    repo = _repository(tmp_path)
    store = repo.state_store
    other = "resident_bbbbbbbbbbbb"
    store.database.write(lambda connection: _create_resident(connection, other))
    actor = "sample_admin"
    early, late = "2026-09-01T00:00:00Z", "2026-09-01T00:00:01Z"
    relay = other + "/message/msg_" + "a" * 32
    for rid, message in [
        (other, _message("other", "another", late)),
        (RESIDENT, {**_message("first", "body", early), "author_id": "@SAMPLE_ADMIN"}),
        (RESIDENT, {**_message("copy", "relay", late), "business_ref": relay}),
        (RESIDENT, _message("answer", "reply", late, "assistant")),
    ]:
        store.mailbox_accept(rid, message)
    ids = [RESIDENT, RESIDENT]
    entries = store.mailbox_entries(ids)
    facts = sorted([e["message_id"], e["place"], e["updated_at"]] for e in entries)
    base = repo.agent_data.chat_signatures(ids).get(RESIDENT, "")
    expected = hashlib.sha256(canonical_json([base, facts]).encode()).hexdigest()
    from management_portal.society_service.lineage import data_mailbox

    def forbid_body(*args):
        raise AssertionError("Activity read decoded a mailbox message")

    monkeypatch.setattr(data_mailbox, "_decode_mailbox_message", forbid_body)
    assert repo.signatures(ids) == {RESIDENT: expected}
    assert repo.user_message_counts(ids) == {RESIDENT: 2}
    summary = repo.conversation_summaries(ids, actor, excluded_business_ref=r"^resident_")[RESIDENT]
    assert summary["user_message_count"] == 1
    assert summary["last_user_actor"] == "@SAMPLE_ADMIN"
    assert summary["actor_request_ids"] == ["first"]
    assert summary["last_user_message_at"] == early
    assert repo.actor_activity(actor, ids) == {RESIDENT: early}
    assert list(repo.actor_activity(actor)) == [other, RESIDENT]


def test_batch_projection_uses_joined_live_identities(monkeypatch):
    """同批读取区分只有历史与只有身份的成员，单独读取仍可查看保留的历史。"""
    repo, (live,) = _population(1)
    retained, empty = "resident_cccccccccccc", "resident_dddddddddddd"
    db = repo.state_store.database
    with db.transaction() as connection:
        _create_resident(connection, empty)
        connection.execute("INSERT INTO conversation_states (resident_id, cursor) VALUES (%s, 23)", (retained,))
    assert repo.current_projection(retained)["cursor"] == 23
    statements = []
    read = db.read

    @contextmanager
    def measure():
        with read() as connection:
            yield QueryGuard(connection, statements=statements)

    with monkeypatch.context() as patch:
        patch.setattr(db, "read", measure)
        batch = repo.current_projections([empty, retained, live, empty])
    assert list(batch) == [empty, live]
    assert batch[empty]["cursor"] == 0 and batch[live]["cursor"] == 17
    assert len(statements) == 1


def test_state_and_counts_bound_mailbox_reads(monkeypatch):
    """State counts queue heads only. Message counts also include members and pending inputs."""
    from types import SimpleNamespace

    repo, (rid, other) = _population(2)
    db = repo.state_store.database
    with db.transaction() as connection:
        connection.execute("""
            INSERT INTO resident_mailbox (resident_id, message_id, place, position, accepted_at, updated_at, message_json)
            SELECT %s, 'item_' || n, 'queue', n, now(), now(), '{"role":"user","content_parts":[]}'
            FROM generate_series(1, 100) n
        """, (rid,))
        connection.execute("""
            INSERT INTO resident_mailbox (resident_id, message_id, place, group_id, accepted_at, updated_at, message_json)
            VALUES (%s, 'member', 'group', 'item_1', now(), now(), '{"content_parts":[]}'),
                   (%s, 'info', 'info', '', now(), now(), '{"role":"agent","content_parts":[]}'),
                   (%s, 'pending', 'pending', '', now(), now(), '{"role":"","content_parts":[]}'),
                   (%s, 'placeholder', 'queue', '', now(), now(), '{}')
        """, (rid, rid, rid, other))
        connection.execute("""UPDATE conversation_states SET state_json = '{"work_state":"running"}'
                              WHERE resident_id = %s""", (rid,))
        connection.execute("""
            INSERT INTO resident_execution_work
                (resident_id, revision, execution_id, input_message_id, event_cursor, preparation_json, progress_json)
            VALUES (%s, 1, 'exec', 'head', 0, '{}', '{"actor":"sample_admin","stop_requested_at":"now"}')
        """, (rid,))
    repo.activity.agent_data = SimpleNamespace(chat_user_counts=lambda requested: {rid: 2})
    rows = []

    class Measure(QueryGuard):
        def execute(self, *args, **kwargs):
            cursor = super().execute(*args, **kwargs)
            rows.append(cursor.rowcount)
            return cursor

    @contextmanager
    def measure(read):
        with read() as connection:
            yield Measure(connection)

    for name in ("read", "read_transaction"):
        monkeypatch.setattr(db, name, partial(measure, getattr(db, name)))
    ids = [other, rid, rid]
    snapshots = repo.state_snapshots(ids)
    assert snapshots[rid]["state"] == dict(work_state="stopping", active_message_id="head",
                                           queued_count=100, intake_state="open")
    assert snapshots[other]["state"]["queued_count"] == 1
    assert rows == [2]
    rows.clear()
    assert repo.states(ids) == {key: value["state"] for key, value in snapshots.items()}
    assert rows == [2]
    rows.clear()
    assert repo.user_message_counts(ids) == {rid: 104}
    assert len(rows) == 1 and rows[0] <= 4
    rows.clear()
    board = repo.projection.runboard_activity(ids)
    assert list(board) == [rid, other]
    assert board[other]["queued_messages"] == []
    assert board[rid]["queued_messages"] == [{"message_id": f"item_{n}"} for n in range(1, 101)]
    assert rows == [2]


def test_visible_page_only_resolves_returned_routes(monkeypatch):
    """A filtered page binds only visible rows up to its limit and resumes at the last returned row."""
    from types import SimpleNamespace
    from management_portal.society_service.resident import directory_domain as directory
    from management_common.database.time import instant

    ids = [f"resident_{n:012x}" for n in range(8)]
    at = "2026-12-12T12:00:00Z"
    pages = [{"activity": dict.fromkeys(ids[:2], at), "next_page_token": "more"},
             {"activity": dict.fromkeys(ids[2:], at), "next_page_token": ""}]
    repo = SimpleNamespace(dismissed_activity=lambda actor: {ids[0]: instant(at)},
                           iter_actor_activity_pages=lambda *args, **kwargs: iter(pages),
                           activity_page_token=lambda rid, when: (rid, when))
    monkeypatch.setattr(directory.resident_conversation_stream, "get_repository", lambda: repo)
    seen = []

    def visible(requested, actor, service):
        seen.extend(requested)
        return [{"resident_id": rid} for rid in requested if rid != ids[2]]

    routes = []
    monkeypatch.setattr(directory.resident_access, "visible_resident_records", visible)
    monkeypatch.setattr(directory.resident_backend, "execution_binding_id", lambda record: record["resident_id"])
    monkeypatch.setattr(directory.resident_backend, "session_routes_for_bindings", lambda keys: routes.extend(keys) or {})
    monkeypatch.setattr(directory.resident_backend, "account_id", lambda record, binding: "test")
    monkeypatch.setattr(directory.resident_conversation_projection_domain, "conversation_family_summaries",
                        lambda ids, actor: {})
    page = directory.list_resident_conversation_activity("sample_admin", page_size=2)
    assert [row["resident_id"] for row in page["residents"]] == [ids[1], ids[3]]
    assert page["next_page_token"] == (ids[3], at)
    assert seen == ids[1:]
    assert routes == [ids[1], ids[3]]
