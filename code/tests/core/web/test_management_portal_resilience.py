"""
:module: platform.core
"""
from __future__ import annotations

from management_portal.notifications import Notification
from management_portal.web import http_agent_workbench
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from management_portal.web import serve_management_portal as portal
from management_portal.web import http_auth, http_responses, web_inbox, web_read_caches


@pytest.fixture(autouse=True)
def isolated_active_agent_cache(monkeypatch):
    cache = web_read_caches.ProjectionCache(5)
    monkeypatch.setattr(web_read_caches, '_ACTIVE_AGENTS_CACHE', cache)
    yield
    cache.invalidate()


class _ResponseHarness:
    def __init__(self, path: str, body: dict[str, object] | None = None) -> None:
        encoded = json.dumps(body or {}).encode("utf-8")
        self.path = path
        self.headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(encoded)),
        }
        self.rfile = BytesIO(encoded)
        self.wfile = BytesIO()
        self.status = 0

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, _name: str, _value: str) -> None:
        return

    def end_headers(self) -> None:
        return


def _await_refresh(cache, actor):
    _await_slot(cache._slots[actor].current)


def _await_slot(slot):
    deadline = time.monotonic() + 3
    while slot.building:
        assert time.monotonic() < deadline
        time.sleep(.005)


def _await_activity(actor):
    _await_refresh(web_read_caches._ACTIVE_AGENTS_CACHE, actor)


def test_active_agent_refresh_bursts_share_a_short_cache_without_locking_projection(
    monkeypatch,
) -> None:
    """短时间内连续读取活跃 agent 共用一次投影结果，收集投影时不持有缓存锁"""
    calls: list[str] = []

    def collect_active_agents(*, actor: str) -> dict[str, object]:
        calls.append(actor)
        return {"status": "ok", "actor": actor}

    service = SimpleNamespace(
        projection=SimpleNamespace(collect_active_agents=collect_active_agents),
    )
    monkeypatch.setattr(web_read_caches, "get_society_service", lambda: service)

    first = web_read_caches._cached_active_agents("reader")
    _await_activity("reader")
    second = web_read_caches._cached_active_agents("reader")

    assert first == second == {"status": "ok", "actor": "reader"}
    assert calls == ["reader"]


def test_active_agent_first_read_survives_repeated_cold_starts(monkeypatch):
    """Even if every poll would miss the cache, a completed build reaches Home."""
    revisions = iter(range(1, 4))
    monkeypatch.setattr(web_read_caches, "get_society_service", lambda: SimpleNamespace(
        projection=SimpleNamespace(collect_active_agents=lambda **_: {
            "ready": True, "revision": next(revisions),
        }),
    ))
    for revision in range(1, 4):
        web_read_caches._invalidate_active_agents_cache("reader", runtime_only=False)
        assert web_read_caches._cached_active_agents("reader") == {"ready": True, "revision": revision}


def test_active_agent_identity_change_detaches_pending_first_result(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def collect(*, actor):
        if not started.is_set():
            started.set()
            assert release.wait(3)
            return {"ready": True, "revision": 1}
        return {"ready": True, "revision": 2}

    monkeypatch.setattr(web_read_caches, "get_society_service", lambda: SimpleNamespace(
        projection=SimpleNamespace(collect_active_agents=collect),
    ))
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(web_read_caches._cached_active_agents, "reader")
        assert started.wait(2)
        web_read_caches._invalidate_active_agents_cache("reader", runtime_only=False)
        try:
            assert web_read_caches._cached_active_agents("reader")["revision"] == 2
        finally:
            release.set()
        assert first.result(timeout=2)["status"] == "loading"
    assert web_read_caches._cached_active_agents("reader")["revision"] == 2


def test_strict_reader_builds_its_own_result_while_a_refresh_is_blocked():
    cache = web_read_caches.ProjectionCache(5)
    started, release = threading.Event(), threading.Event()

    def blocked():
        started.set()
        assert release.wait(2)
        return 1

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cache.get, "same", blocked)
        assert started.wait(1)
        try:
            assert pool.submit(cache.get, "same", lambda: 2).result(timeout=1) == 2
        finally:
            release.set()
        assert first.result(timeout=1) == 1
    assert cache.get("same", lambda: pytest.fail("lost completed snapshot")) == 2


def test_coalescing_read_cache_does_not_publish_snapshot_invalidated_mid_build() -> None:
    """合并读缓存不保存构建期间已被失效的快照，下次读取重新构建"""
    cache = web_read_caches.ProjectionCache(5)
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def build() -> dict[str, int]:
        nonlocal calls
        calls += 1
        revision = calls
        if revision == 1:
            started.set()
            assert release.wait(timeout=2)
        return {"revision": revision}

    with ThreadPoolExecutor(max_workers=1) as executor:
        stale = executor.submit(cache.get, "same", build)
        assert started.wait(timeout=1)
        cache.invalidate()
        release.set()
        assert stale.result(timeout=2) == {"revision": 1}

    assert cache.get("same", build) == {"revision": 2}
    assert calls == 2


def test_coalescing_read_cache_serves_stale_while_refreshing_and_on_error() -> None:
    """合并读缓存刷新期间和刷新失败后都返回旧值"""
    cache = web_read_caches.ProjectionCache(0)
    assert cache.get("same", lambda: {"revision": 1}) == {"revision": 1}
    started = threading.Event()
    release = threading.Event()

    def fail_refresh() -> dict[str, int]:
        started.set()
        assert release.wait(timeout=2)
        raise TimeoutError("backend is temporarily saturated")

    assert cache.get("same", fail_refresh) == {"revision": 1}
    assert started.wait(timeout=1)
    assert cache.get("same", lambda: {"revision": 2}) == {"revision": 1}
    release.set()
    _await_refresh(cache, "same")


def test_coalescing_read_cache_preserves_committed_snapshot_during_invalidation() -> None:
    """合并读缓存以保留旧值方式失效时，刷新完成前继续返回已提交的快照"""
    cache = web_read_caches.ProjectionCache(30)
    assert cache.get("same", lambda: {"revision": 1}) == {"revision": 1}
    started = threading.Event()
    release = threading.Event()

    def refresh() -> dict[str, int]:
        started.set()
        assert release.wait(timeout=2)
        return {"revision": 2}

    cache.invalidate(preserve_stale=True)
    assert cache.get("same", refresh) == {"revision": 1}
    assert started.wait(timeout=1)
    assert cache.get("same", refresh) == {"revision": 1}
    release.set()
    _await_refresh(cache, "same")
    assert cache.get("same", refresh) == {"revision": 2}


def test_schedule_cold_build_survives_refresh_and_preserves_viewer_context(monkeypatch) -> None:
    """定时任务状态首次构建不被过期打断，并沿用查看者的上下文变量"""
    from contextvars import ContextVar

    cache = web_read_caches.ProjectionCache(30)
    monkeypatch.setattr(web_read_caches, "_SCHEDULED_TRIGGERED_READ_CACHE", cache)
    started, release = threading.Event(), threading.Event()
    viewer = ContextVar("scheduled_viewer", default="missing")
    calls = []
    def build(actor):
        calls.append((actor, viewer.get()))
        started.set()
        assert release.wait(timeout=2)
        return {"loaded": True, "status": "ok", "items": ["schedule"]}
    monkeypatch.setattr(web_read_caches.scheduled_triggered_monitor, "get_scheduled_triggered_status", build)
    token = viewer.set("current-subject")
    try:
        assert web_read_caches._cached_scheduled_triggered_status("viewer")["loaded"] is False
        assert started.wait(timeout=1)
        cache.expire("viewer")
        assert web_read_caches._cached_scheduled_triggered_status("viewer")["status"] == "loading"
        release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = web_read_caches._cached_scheduled_triggered_status("viewer")
            if result["loaded"]:
                break
            time.sleep(0.01)
        assert result["items"] == ["schedule"]
        assert calls == [("viewer", "current-subject")]
    finally:
        release.set()
        viewer.reset(token)


@pytest.mark.parametrize("warm", [False, True])
def test_schedule_post_mutation_http_read_waits_for_new_build(monkeypatch, warm) -> None:
    """A committed control cannot read an old cold or stale monitor rebuild."""
    from management_portal.web import http_agent_status, http_responses

    cache = web_read_caches.ProjectionCache(30)
    monkeypatch.setattr(web_read_caches, "_SCHEDULED_TRIGGERED_READ_CACHE", cache)
    old = {"loaded": True, "items": [{"paused": False}]}
    new = {"loaded": True, "items": [{"paused": True}]}
    if warm:
        cache.get("viewer", lambda: old)
        cache.expire("viewer")
    started, release = threading.Event(), threading.Event()
    fresh_started, fresh_release = threading.Event(), threading.Event()
    calls = []

    def build(actor):
        calls.append(actor)
        if len(calls) == 1:
            started.set()
            assert release.wait(timeout=5)
            return old
        fresh_started.set()
        assert fresh_release.wait(timeout=5)
        return new

    monkeypatch.setattr(web_read_caches.scheduled_triggered_monitor, "get_scheduled_triggered_status", build)
    monkeypatch.setattr(http_responses, "_serve_json", lambda request, status, data: (status, data))
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        web_read_caches._cached_scheduled_triggered_status("viewer")
        assert started.wait(timeout=1)
        old_slot = cache._slots["viewer"].current
        # The actual HTTP adapter must propagate fresh mode after SetComponentPaused.
        response = pool.submit(http_agent_status.scheduled_triggered, None,
                               urlparse("/api/agent-status/scheduled-triggered?refresh=1&fresh=1"), "viewer")
        assert fresh_started.wait(timeout=1)
        assert not response.done(), "Post-mutation read may not return a loading or stale plan"
        fresh_release.set()
        assert response.result(timeout=2) == (200, new)
        release.set()
        _await_slot(old_slot)
        assert web_read_caches._cached_scheduled_triggered_status("viewer") == new
        assert calls == ["viewer", "viewer"]
    finally:
        release.set()
        fresh_release.set()
        pool.shutdown(wait=True)


def test_schedule_refresh_does_not_publish_a_pre_mutation_rebuild(monkeypatch) -> None:
    """定时任务状态刷新不发布修改前开始的旧重建结果，以修改后的重建为准"""
    cache = web_read_caches.ProjectionCache(30)
    monkeypatch.setattr(web_read_caches, "_SCHEDULED_TRIGGERED_READ_CACHE", cache)
    old = {"loaded": True, "items": [{"paused": False}]}
    new = {"loaded": True, "items": [{"paused": True}]}
    cache.get("viewer", lambda: old)
    started, release = threading.Event(), threading.Event()
    calls = []

    def build(actor):
        calls.append(actor)
        if len(calls) == 1:
            started.set()
            assert release.wait(timeout=2)
            return old
        return new

    monkeypatch.setattr(web_read_caches.scheduled_triggered_monitor, "get_scheduled_triggered_status", build)
    try:
        cache.expire("viewer")
        assert web_read_caches._cached_scheduled_triggered_status("viewer")["refreshing"] is True
        assert started.wait(timeout=1)
        old_slot = cache._slots["viewer"].current
        cache.expire("viewer")  # The pause commits while an older read is blocked.
        assert web_read_caches._cached_scheduled_triggered_status("viewer")["refreshing"] is True
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and web_read_caches._cached_scheduled_triggered_status("viewer") != new:
            time.sleep(0.01)
        assert web_read_caches._cached_scheduled_triggered_status("viewer") == new
        release.set()
        _await_slot(old_slot)
        assert web_read_caches._cached_scheduled_triggered_status("viewer") == new
        assert calls == ["viewer", "viewer"]
    finally:
        release.set()


def test_the_inbox_read_after_opening_a_chat_shows_it_read(monkeypatch) -> None:
    """打开 Chat 后再次读取收件箱时显示为已读

    打开 Resident Chat 记录已读后，浏览器紧接着重新读取该 Resident 的收件箱条目，服务器不得返回记录已读之前缓存的未读副本；其他用户的缓存不受影响。
    """
    # Opening a Chat records the read, then the browser reads the Resident's
    # Inbox entry again. A copy cached before the read put the unread mark back.
    cache = web_read_caches.ProjectionCache(30)
    monkeypatch.setattr(web_read_caches, "_AGENT_CONVERSATION_READ_CACHE", cache)
    unread = {"sample_admin": True}
    monkeypatch.setattr(web_inbox.conversation_read_state, "set_read", lambda actor, *_args, **_kwargs: unread.update(
        {actor: False}) or {"unread": False, "pinned": False, "read_revision": 2, "dismissed_through": ""})
    monkeypatch.setattr(web_inbox, "_publish_conversation_read_changes", lambda *_args, **_kwargs: None)
    mine, theirs = ("sample_admin", "resident_a", 50, ""), ("sample_guest", "resident_a", 50, "")
    assert cache.get(mine, lambda: {"unread": unread["sample_admin"]}) == {"unread": True}
    assert cache.get(theirs, lambda: {"unread": True}) == {"unread": True}
    started, release = threading.Event(), threading.Event()

    def slow_build() -> dict[str, bool]:
        started.set()
        assert release.wait(timeout=2)
        return {"unread": True}

    cache.expire(mine)  # a rebuild that began before the read
    threading.Thread(target=cache.get, args=(mine, slow_build), daemon=True).start()
    assert started.wait(timeout=1)

    web_inbox._set_agent_conversation_read_state("sample_admin", "resident:resident_a", unread=False)
    web_read_caches._invalidate_agent_conversation_cache()
    release.set()
    assert cache.get(mine, lambda: {"unread": unread["sample_admin"]}) == {"unread": False}
    assert cache.get(theirs, lambda: {"unread": True}) == {"unread": True}


def test_coalescing_read_cache_returns_cold_value_while_first_build_runs() -> None:
    """合并读缓存首次构建期间返回冷启动占位值，构建完成后返回结果"""
    cache = web_read_caches.ProjectionCache(30)
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def build() -> dict[str, object]:
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=2)
        return {"loaded": True, "items": ["ready"]}

    cold = {"loaded": False, "items": []}
    assert cache.get("same", build, cold_value=cold) is cold
    assert started.wait(timeout=1)
    assert cache.get("same", build, cold_value=cold) is cold
    assert calls == 1
    release.set()
    _await_refresh(cache, "same")
    assert cache.get("same", build, cold_value=cold) == {
        "loaded": True,
        "items": ["ready"],
    }
    assert calls == 1


def test_active_agent_cache_serves_expired_snapshot_while_one_refreshes(
    monkeypatch,
) -> None:
    """活跃 agent 缓存过期后由一个后台刷新重建，期间继续返回旧快照"""
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def collect_active_agents(*, actor: str) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls == 2:
            started.set()
            assert release.wait(timeout=2)
        return {"status": "ok", "actor": actor, "revision": calls}

    service = SimpleNamespace(
        projection=SimpleNamespace(collect_active_agents=collect_active_agents),
    )
    monkeypatch.setattr(web_read_caches, "get_society_service", lambda: service)
    monkeypatch.setattr(web_read_caches._ACTIVE_AGENTS_CACHE, "ttl_seconds", 0.0)

    assert web_read_caches._cached_active_agents("reader")["revision"] == 1
    _await_activity("reader")
    assert web_read_caches._cached_active_agents("reader")["revision"] == 1
    assert started.wait(timeout=1)
    assert web_read_caches._cached_active_agents("reader")["revision"] == 1
    release.set()
    _await_activity("reader")
    assert web_read_caches._ACTIVE_AGENTS_CACHE._slots["reader"].current.snapshot.value["revision"] == 2


def test_active_agent_changes_coalesce_while_building_then_refresh(
    monkeypatch,
) -> None:
    """活动变更复用进行中的读取，首个结果可见并触发后续刷新"""
    first_started = threading.Event()
    release_first = threading.Event()
    call_lock = threading.Lock()
    calls: list[int] = []

    def collect_active_agents(*, actor: str) -> dict[str, object]:
        assert actor == "reader"
        with call_lock:
            revision = len(calls) + 1
            calls.append(revision)
        if revision == 1:
            first_started.set()
            assert release_first.wait(3)
        return {"status": "ok", "revision": revision}

    service = SimpleNamespace(
        projection=SimpleNamespace(collect_active_agents=collect_active_agents),
    )
    monkeypatch.setattr(web_read_caches, "get_society_service", lambda: service)

    monkeypatch.setattr(web_read_caches, "_ACTIVE_AGENTS_COLD_WAIT_SECONDS", 0.05)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stale_refresh = pool.submit(web_read_caches._cached_active_agents, "reader")
        assert first_started.wait(3)
        try:
            payload = web_read_caches._portal_change_payload(
                "reader",
                [
                    Notification(
                        sequence=1, received_at=0,
                        subject="portal.projection.changed.active-agents.snapshot",
                        payload={"kind": "changed", "scope": "runtime"},
                    )
                ],
                {"projection"},
            )
            for _ in range(3):
                web_read_caches._invalidate_active_agents_cache("reader", runtime_only=True)
                fresh = web_read_caches._cached_active_agents("reader")
            assert calls == [1]
        finally:
            release_first.set()
        stale = stale_refresh.result(timeout=3)

    _await_activity("reader")
    assert web_read_caches._cached_active_agents("reader")["revision"] == 1
    _await_activity("reader")
    cached = web_read_caches._cached_active_agents("reader")
    assert payload["projections"] == {"active-agents": ["snapshot"]}
    assert stale["status"] == fresh["status"] == "loading"
    assert cached == {"status": "ok", "revision": 2}
    assert calls == [1, 2]


def test_agent_workbench_get_and_post_share_error_conversion(monkeypatch, subtests, isolated_portal_case):
    """工作台接口把参数、权限、缺失、冲突、发现服务不可用和内部错误转换为对应 HTTP 状态"""
    for error, expected_status in [
        (ValueError("invalid request"), 400),
        (PermissionError("access denied"), 403),
        (FileNotFoundError("missing resource"), 404),
            (FileExistsError("resource exists"), 409),
            (http_responses.ResidentDiscoveryUnavailable("discovery unavailable"), 503),
            (RuntimeError("backend failed"), 500),
    ]:
        with subtests.test(error=error, expected_status=expected_status), isolated_portal_case() as case_path:
            with monkeypatch.context() as monkeypatch:
                def fail(*_args: object, **_kwargs: object) -> dict[str, object]:
                    raise error

                monkeypatch.setattr(
                    http_agent_workbench,
                    "local_terminal_backend",
                    SimpleNamespace(open_terminal=fail),
                )

                post_handler = _ResponseHarness("/api/agent-workbench/local-terminal/start")
                portal._AGENT_WORKBENCH_HTTP.post_local_terminal_start(post_handler, {}, 'reader')

                assert post_handler.status == expected_status
                get_payload = json.loads(post_handler.wfile.getvalue())
                expected_message = "Portal request failed" if expected_status == 500 else str(error)
                assert get_payload["error"] == expected_message
                assert get_payload["http_status"] == expected_status
                assert get_payload["message"] == expected_message
                assert get_payload["code"].startswith("operation.")




def test_active_agent_failed_refresh_returns_stale_rows_with_error(monkeypatch):
    """活跃 agent 刷新失败时返回旧数据并附带错误信息"""
    done = threading.Event()
    def fail(**kwargs):
        raise RuntimeError('projection unavailable')
    monkeypatch.setattr(web_read_caches, 'get_society_service', lambda: SimpleNamespace(projection=SimpleNamespace(collect_active_agents=fail)))
    web_read_caches._ACTIVE_AGENTS_CACHE.get('failed-reader', lambda: {'revision': 1})
    web_read_caches._ACTIVE_AGENTS_CACHE.expire('failed-reader')
    assert web_read_caches._cached_active_agents('failed-reader')['refreshing']
    _await_activity('failed-reader')
    snapshot = web_read_caches._cached_active_agents('failed-reader')
    assert snapshot['revision'] == 1
    assert not snapshot['refreshing']
    assert snapshot['error'] == 'projection unavailable'


def test_schedule_progress_keeps_cold_builder_and_refreshes_its_result(monkeypatch):
    from management_portal.web import home_changes
    cache = web_read_caches.ProjectionCache(30)
    monkeypatch.setattr(home_changes, "_SCHEDULED_TRIGGERED_READ_CACHE", cache)
    monkeypatch.setattr(web_read_caches, "_SCHEDULED_TRIGGERED_READ_CACHE", cache)
    release = threading.Event()
    calls = []

    def build(actor):
        calls.append(actor)
        if len(calls) == 1:
            assert release.wait(timeout=3)
        return {"loaded": True, "items": [len(calls)]}

    monkeypatch.setattr(web_read_caches.scheduled_triggered_monitor, "get_scheduled_triggered_status", build)
    read = web_read_caches._cached_scheduled_triggered_status
    try:
        assert not read("viewer")["loaded"]
        slot = cache._slots["viewer"].current
        for source in ("ListTriggerPaths", "GetComponentRuntime", "ListScriptRuns"):
            home_changes._schedule_changed({("lineage_a", source)})
            assert not read("viewer")["loaded"]
            assert cache._slots["viewer"].current is slot
    finally:
        release.set()
    _await_slot(slot)
    assert read("viewer") == {"loaded": True, "items": [1], "refreshing": True}
    _await_slot(slot)
    assert read("viewer")["items"] == [2]
    home_changes._schedule_changed({("lineage_a", "ListTriggerPaths")})
    assert read("viewer", fresh=True)["items"] == [3]
    assert read("viewer") == {"loaded": True, "items": [3]}
    home_changes._schedule_changed({("lineage_a", "GetLineage")})
    assert not cache.diagnostics()["entries"]
