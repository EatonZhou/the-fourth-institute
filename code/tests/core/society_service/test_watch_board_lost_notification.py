"""A healthy notification clock can still miss a committed board entry."""
from contextlib import closing
from types import SimpleNamespace

from management_portal.society_service.isa import blackboard


def test_board_rereads_after_sixty_seconds_of_healthy_silence(monkeypatch):
    now = 0.0
    from management_common.portal.database import portal_database
    db = portal_database(schema="society")
    board, lineage = "board_123456789abc", "lineage_123456789abc"
    with db.transaction() as conn:
        conn.execute("INSERT INTO lineages(lineage_id) VALUES (%s)", (lineage,))
        conn.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'blackboard')", (board, lineage))
        conn.execute("INSERT INTO lineage_components(node_id) VALUES (%s)", (board,))

    def commit(seq):
        with db.transaction() as conn:
            conn.execute("INSERT INTO blackboard_entries(board_id,seq,entry_id,author_id,created_at) "
                         "VALUES (%s,%s,%s,'author',now())", (board, seq, f"entry-{seq}"))

    commit(1)
    reads = []

    def wait(token, seconds):
        nonlocal now
        now += seconds
        assert now <= 60
        return False

    read_page = blackboard.blackboard_storage.list_entries

    def page(conn, **kwargs):
        reads.append(now)
        return read_page(conn, **kwargs)

    clock = SimpleNamespace(current=lambda token: True, wait=wait)
    timer = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(blackboard.watch_state, "snapshot", lambda *subjects: (clock, 1))
    monkeypatch.setattr(blackboard.watch_state, "time", timer)
    monkeypatch.setattr(blackboard, "time", timer)
    monkeypatch.setattr(blackboard, "wait_for_shutdown", lambda timeout: False)
    monkeypatch.setattr(blackboard.blackboard_storage, "list_entries", page)
    args = {"lineage_id": lineage, "board_id": board, "after_cursor": 1}
    with closing(blackboard.watch_board(SimpleNamespace(argument=args.get, caller="reader"))) as stream:
        assert next(stream) == []
        commit(2)
        assert next(stream) == []
        assert next(stream) == []
        batch = next(stream)
        assert batch[0]["cursor"] == 2
        assert [entry["seq"] for entry in batch[0]["entries"]] == [2]
        assert reads == [0, 60]
