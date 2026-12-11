':design: decision_71aa039e3211\n\n:module: lineage.service'
from types import SimpleNamespace

from management_portal.society_service.lineage import domain as lineage_domain, reads as lineage_reads, state as lineage_state


def test_slow_message_counts_do_not_block_same_key_other_lineages_or_definition_cache(monkeypatch):
    """消息计数计算不阻塞其他团队的读取

    同一团队、其他团队与定义缓存均可独立读取。

    :design-point:
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from management_portal.society_service.lineage.read_cache import LineageReadCache

    cache = LineageReadCache()
    monkeypatch.setattr(lineage_state, "_LINEAGE_READ_CACHE", cache)
    monkeypatch.setattr(lineage_reads, "_lineage_read_cache_key", lambda lid, actor: ("test", lid, actor))
    monkeypatch.setattr(lineage_reads, "get_lineage_slice", lambda lid, actor, **kw: {"lineage_id": lid, "revision": 1, "nodes": []})
    monkeypatch.setattr(lineage_reads.conversation_stream, "get_repository", lambda: SimpleNamespace(cursors=lambda ids: {}))
    entered, release = Event(), Event()
    reads = []

    def build(lid, actor, lineage):
        reads.append(lid)
        if lid == "slow" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return {"lineage_id": lid, "sessions": []}

    monkeypatch.setattr(lineage_reads, "_build_node_message_counts_payload", build)
    with ThreadPoolExecutor(max_workers=4) as pool:
        slow = pool.submit(lineage_reads.get_node_message_counts, "slow", "viewer")
        try:
            assert entered.wait(2)
            same = pool.submit(lineage_reads.get_node_message_counts, "slow", "viewer")
            unrelated = pool.submit(lineage_reads.get_node_message_counts, "other", "viewer")
            definition = pool.submit(cache.get, "view", ("test", "slow", "viewer"), 1)
            assert same.result(timeout=1)["lineage_id"] == "slow"
            assert unrelated.result(timeout=1)["lineage_id"] == "other"
            assert definition.result(timeout=1) is None
        finally:
            release.set()
        assert slow.result() == same.result()
    assert reads.count("slow") == 2


def test_node_message_count_cache_tracks_conversation_cursor(monkeypatch):
    """消息计数缓存随对话游标变化重新计算

    :design-point:"""
    lineage_id = "lineage_0123456789ab"
    resident_id = "resident_0123456789ab"
    lineage = {
        "lineage_id": lineage_id,
        "revision": 7,
        "nodes": [{"id": resident_id}],
    }
    cursor = {resident_id: 1}
    counts = {resident_id: 0}
    reads = []

    monkeypatch.setattr(lineage_reads, "get_lineage_slice", lambda *args, **kw: lineage)
    monkeypatch.setattr(lineage_reads.conversation_stream, "get_repository", lambda: SimpleNamespace(cursors=lambda ids: cursor))

    def message_counts(_resident_ids, _actor):
        reads.append(dict(counts))
        return dict(counts)

    monkeypatch.setattr(
        lineage_domain.resident_domain,
        "get_resident_user_message_counts",
        message_counts,
    )
    monkeypatch.setattr(
        lineage_domain.resident_domain,
        "get_resident_context_pressures",
        lambda *_: {},
    )
    lineage_state._LINEAGE_READ_CACHE.clear("message_counts")

    first = lineage_reads.get_node_message_counts(lineage_id, "sample_admin")
    assert first["sessions"][0]["user_message_count"] == 0
    assert len(reads) == 1
    assert lineage_reads.get_node_message_counts(lineage_id, "sample_admin") == first
    assert len(reads) == 1

    counts[resident_id] = 1
    cursor[resident_id] = 2
    updated = lineage_reads.get_node_message_counts(lineage_id, "sample_admin")
    assert updated["sessions"][0]["user_message_count"] == 1
    assert len(reads) == 2


def test_message_counts_check_access_before_cache_lookup_and_isolate_actors(monkeypatch):
    import pytest
    from management_portal.society_service.lineage.read_cache import LineageReadCache

    allowed = {"alice", "bob"}
    builds = []

    def authorized_slice(lid, actor, **kwargs):
        if actor not in allowed:
            raise PermissionError(actor)
        return {"lineage_id": lid, "revision": 1, "nodes": []}

    def build(lid, actor, lineage):
        builds.append(actor)
        return {"sessions": [actor]}

    monkeypatch.setattr(lineage_state, "_LINEAGE_READ_CACHE", LineageReadCache())
    monkeypatch.setattr(lineage_reads, "get_lineage_slice", authorized_slice)
    monkeypatch.setattr(lineage_reads.conversation_stream, "get_repository", lambda: SimpleNamespace(cursors=lambda ids: {}))
    monkeypatch.setattr(lineage_reads, "_build_node_message_counts_payload", build)
    read = lineage_reads.get_node_message_counts
    read("lineage", "alice")["sessions"].clear()
    assert read("lineage", "bob")["sessions"] == ["bob"]
    assert read("lineage", "alice")["sessions"] == ["alice"]
    allowed.remove("alice")
    with pytest.raises(PermissionError):
        read("lineage", "alice")
    assert builds == ["alice", "bob"]
