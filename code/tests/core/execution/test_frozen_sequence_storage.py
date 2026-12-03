"""A nested Fork shares packed storage while preserving its independent history."""
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.agent_data.sequence_storage import page_sql
from scripts.migrations.compact_agent_traces import migrate


def test_migration_retry_refreshes_the_reverse_lookup_and_keeps_edits_working():
    store = AgentDataStore()
    segment = store.put_segment(segment_type="input", content="kept")
    store.ensure_agent("review")
    store.append_agent_segments("review", [segment], actor_ref="test")
    trace = store.trace_sequence_id("review")
    with store.database.transaction() as c:
        c.execute("""CREATE OR REPLACE VIEW sequence_segments AS
            SELECT s.sequence_id,m.ordinal,g.segment_id FROM sequence_member_keys m
            JOIN sequences s USING(sequence_key) JOIN segments g USING(segment_key)""")
        assert migrate(c) == {"state": "compact", "changed": True, "refreshed_sequence_view": True}
        assert migrate(c) == {"state": "compact", "changed": False}
        assert c.execute("SELECT sequence_id FROM sequence_segments WHERE segment_id=%s",
                         (segment,)).fetchone()[0] == trace
        c.execute("DELETE FROM sequence_segments WHERE sequence_id=%s", (trace,))
    assert store.sequence_segment_ids(trace) == []


def test_shared_ranges_freeze_partial_stale_and_nested_forks():
    store = AgentDataStore()
    keys = [store.put_segment(segment_id=f"arbitrary-{n}", segment_type="input", content=str(n)) for n in range(8)]
    store.ensure_agent("parent")
    store.append_agent_segments("parent", keys[:6], actor_ref="test")

    def fork(source, target, selection):
        return store.fork_agent(source_agent_id=source, target_agent_id=target, segment_ids=selection, actor_ref="test")

    selected = [keys[1], keys[2], keys[4], keys[6]]
    child = fork("parent", "child", selected)["trace_sequence_id"]
    grand = fork("child", "grand", selected)["trace_sequence_id"]
    parent = store.trace_sequence_id("parent")
    with store.database.transaction() as c:
        assert c.execute("SELECT count(*) FROM sequence_members").fetchone()[0] == 7
        # A compacted/read-only source selection may already be outside the
        # parent's current trace. It is local to the child and shared by its Fork.
        c.execute("UPDATE sequence_segments SET segment_id=%s WHERE sequence_id=%s AND ordinal=2", (keys[7], parent))
        c.execute("DELETE FROM sequence_segments WHERE sequence_id=%s AND ordinal=1", (child,))
        assert [row['segment_key'] for row in c.execute(page_sql(newest_first=True), (grand, 2, 4, 1))] == [
            c.execute("SELECT segment_key_of(%s)", (keys[4],)).fetchone()[0]]
    assert store.sequence_segment_ids(parent) == [keys[0], keys[7], *keys[2:6]]
    assert store.sequence_segment_ids(child) == selected[1:]
    assert store.sequence_segment_ids(grand) == selected
    assert [s['segment_id'] for s in store.read_sequence(grand, offset=1, limit=2)['segments']] == selected[1:3]
    assert fork("parent", "child", selected)["trace_sequence_id"] == child


def test_one_payload_can_have_two_segment_media_types():
    store = AgentDataStore()
    ids = [store.put_segment(segment_type="input", content=b'42', content_type=mime)
           for mime in ["application/json", "text/plain"]]
    assert [store.segment(k)['content'] for k in ids] == [42, "42"]
    assert len({store.segment(k)['content_ref'] for k in ids}) == 1


def test_fork_during_parent_replacement_preserves_earlier_selection():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    store = AgentDataStore()
    original, replacement = [store.put_segment(segment_type="input", content=x) for x in ("old", "new")]
    store.ensure_agent("active-parent")
    store.append_agent_segments("active-parent", [original], actor_ref="test")
    trace = store.trace_sequence_id("active-parent")
    started = Event()

    def fork():
        started.set()
        return store.fork_agent(source_agent_id="active-parent", target_agent_id="future-child",
                                segment_ids=[original], actor_ref="test")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.database.transaction() as c:
            c.execute("UPDATE sequence_segments SET segment_id=%s WHERE sequence_id=%s AND ordinal=1",
                      (replacement, trace))
            child = pool.submit(fork)
            assert started.wait(timeout=5)
        frozen = child.result(timeout=10)["trace_sequence_id"]
    assert store.sequence_segment_ids(trace) == [replacement]
    assert store.sequence_segment_ids(frozen) == [original]


def test_last_owner_deletion_collects_detached_blocks():
    store = AgentDataStore()
    original = store.put_segment(segment_type="input", content="inherited")
    store.ensure_agent("owner")
    store.append_agent_segments("owner", [original], actor_ref="test")
    child = store.fork_agent(source_agent_id="owner", target_agent_id="other",
                             segment_ids=[original], actor_ref="test")["trace_sequence_id"]
    parent = store.trace_sequence_id("owner")
    with store.database.transaction() as c:
        for owner, trace in [("owner", parent), ("other", child)]:
            c.execute("DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s)", (trace,))
            c.execute("DELETE FROM agents WHERE agent_id=%s", (owner,))
            c.execute("DELETE FROM sequences WHERE sequence_id=%s", (trace,))
            if owner == "owner":
                assert c.execute("SELECT segment_id FROM sequence_segments WHERE sequence_id=%s", (child,)).fetchone()[0] == original
        assert c.execute("SELECT count(*) FROM sequence_members WHERE segment_key=segment_key_of(%s)", (original,)).fetchone()[0] == 0


def test_export_a_child_materializes_only_its_frozen_selection():
    from management_portal.distribution.database import read_snapshot

    store = AgentDataStore()
    selected, private = [store.put_segment(segment_type="input", content=x, created_by_agent_id="parent")
                         for x in ("selected", "parent only")]
    store.ensure_agent("parent")
    store.append_agent_segments("parent", [selected, private], actor_ref="test")
    store.fork_agent(source_agent_id="parent", target_agent_id="child", segment_ids=[selected], actor_ref="test")
    with read_snapshot() as snapshot:
        result = snapshot.historical_rows(["child"], [])
        snapshot.prepare_references(result, [])
    seq, = result["agent", "sequences"]
    seg, = result["agent", "segments"]
    member, = result["agent", "sequence_members"]
    assert seg["segment_id"] == selected
    assert (member["block_key"], member["ordinal"], member["segment_key"]) == (seq["tail_key"], 1, seg["segment_key"])
