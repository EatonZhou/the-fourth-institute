"""Two authenticated /api/events subscriptions receiving another process's NATS messages."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, closing
import json
import multiprocessing
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from management_portal.identity.portal_session_auth import session_cookie_name
from management_portal.notifications import AsyncNotificationFanout, RealtimeConnectionLifecycle, bus
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.portal_asgi_test_support import _request

ARTICLE = "article_123456789abc"
REPO = "repo_123456789abc"


def _publish(url, pipe):
    bus.nats_enabled = lambda: True
    bus.nats_url = lambda: url
    publisher = bus.NatsNotificationPublisher(component="test-ui-writer")
    bus._PUBLISHER = publisher
    watcher = None
    try:
        while (events := pipe.recv()) is not None:
            if isinstance(events, dict):
                from management_common.runtime_configuration import using_configuration
                from management_portal.features.notice_board.backend import NoticeBoardBackend
                from management_portal.features.paper import store as paper
                with using_configuration(events["configuration"]):
                    paper._write_paper_run_record(events["paper"], {"job_id": "fanout-run", "kind": "summary",
                                                 "status": "queued", "actor": "alice"})
                    post = NoticeBoardBackend().create_post("alice", "Shared event", "Reply @bob")
                    pipe.send(post["post"]["post_id"])
                continue
            if isinstance(events, Path):
                from management_portal.notifications.content_files import RegisteredFileEvents
                events_root = events
                watcher = RegisteredFileEvents({"article"}, discover=lambda types: [(ARTICLE, events_root)])
                continue
            for topic, target, actor, *scope in events:
                if scope:
                    from management_portal.notifications.subjects import business_projection_subject
                    payload = {"lineage_id": scope[0], "source_read": scope[2] if len(scope) > 2 else "GetLineage"}
                    if len(scope) > 1:
                        payload["resident_id"] = scope[1]
                    publisher.publish(business_projection_subject(topic, target), payload)
                else:
                    bus.publish_projection_change(topic, target, actor=actor, fields=["content"])
    finally:
        if watcher:
            watcher.stop()
        publisher.close()


@pytest.fixture
def event_writer(tmp_path, monkeypatch):
    from management_portal.web import asgi

    executable = shutil.which("nats-server")
    if executable is None:
        pytest.skip("nats-server unavailable")
    # This optional watcher is unrelated to native UI topics.
    monkeypatch.setattr(asgi, "ensure_knowledge_archive_projection_watcher", lambda: None, raising=False)
    with ExitStack() as stack:
        broker = subprocess.Popen([executable, "-a", "127.0.0.1", "-p", "-1", "--ports_file_dir", str(tmp_path)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(broker.wait, 5)
        stack.callback(broker.terminate)
        ports = Path(tmp_path, f"nats-server_{broker.pid}.ports")
        deadline = time.monotonic() + 5
        while not ports.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        url, = json.loads(ports.read_text())["nats"]
        monkeypatch.setattr(bus, "nats_enabled", lambda: True)
        monkeypatch.setattr(bus, "nats_url", lambda: url)
        listener = bus.ensure_notification_listener()
        stack.callback(bus.close_notifications)
        deadline = time.monotonic() + 8
        while not listener.health()["connected"] and time.monotonic() < deadline:
            time.sleep(.02)
        assert listener.health()["connected"]
        ctx = multiprocessing.get_context("spawn")
        control, child = ctx.Pipe()
        stack.enter_context(closing(control))
        worker = ctx.Process(target=_publish, args=(url, child), daemon=True)
        worker.start()
        child.close()
        stack.callback(worker.join, 8)
        stack.callback(control.send, None)
        yield control


def test_cross_process_sse_authorization_and_reconnect(permissions, event_writer):
    permissions.users("alice", "bob")
    permissions.place(Fact("article", ARTICLE), Fact("repo", REPO), Fact("lineage", "lineage_123456789abc"))
    permissions.place(Fact("resident", "resident_123456789abc"))
    permissions.deny("alice", "resident_123456789abc")
    permissions.deny("bob", "lineage_123456789abc")
    permissions.deny("bob", ARTICLE)
    permissions.deny("bob", REPO)
    asyncio.run(_exercise(event_writer, permissions))


def test_committed_paper_and_notice_reach_web(permissions, event_writer, isolated_portal_case):
    from management_common.runtime_configuration import configuration
    with isolated_portal_case():
        permissions.users("alice", "bob")
        asyncio.run(_exercise(event_writer, permissions, configuration()))


async def _exercise(control, permissions, configuration=None):
    from management_portal.web import asgi

    fanout = AsyncNotificationFanout(bus.get_notification_hub())
    fanout.start()
    with ThreadPoolExecutor(2) as executor:
        app = SimpleNamespace(state=SimpleNamespace(
            notification_fanout=fanout, sse_payload_executor=executor,
            realtime_lifecycle=RealtimeConnectionLifecycle(),
            resolve_browser_session={"a-session": "alice", "b-session": "bob"}.get,
        ))

        async def subscribe(cookie):
            request = _request("/api/events?domains=projection", app=app,
                               headers={"Cookie": f"{session_cookie_name()}={cookie}"})
            response = await asgi.portal_events(request)
            assert response.status_code == 200
            stream = response.body_iterator
            assert await anext(stream) == b"retry: 1500\n\n"
            ready = await anext(stream)
            assert b"event: portal-ready" in ready and b'"snapshot_required":true' in ready
            return stream

        # Use a declared broadcast to bound each batch on this isolated broker.
        async def through_barrier(stream):
            result = {}
            while True:
                frame = await asyncio.wait_for(anext(stream), 8)
                if b"event: portal-change" not in frame:
                    continue
                data = json.loads(frame.split(b"data: ", 1)[1])
                if configuration is not None and data["snapshot_required"]:
                    continue
                assert not data["snapshot_required"], data
                if configuration is None:
                    assert not data["projection_details"]
                assert set(data["changed"]["projection"]) == {
                    key for targets in data["projections"].values() for key in targets
                }
                for topic, targets in data["projections"].items():
                    result.setdefault(topic, set()).update(targets)
                if "token-usage" in result:
                    del result["token-usage"]
                    return result

        streams = []
        try:
            alice, bob = await subscribe("a-session"), await subscribe("b-session")
            streams.extend((alice, bob))
            if configuration is not None:
                from management_portal.features.paper import store as paper
                from management_portal.features.notice_board.backend import NoticeBoardBackend, mailbox_key
                from management_portal.society_service.conversation import read_state
                paper_id = "paper_123456789abc"
                permissions.place(Fact("paper", paper_id))
                from management_portal.web.web_isa import watch_inbox

                def mailbox(cursor):
                    args = {"user_id": "bob", "after_cursor": cursor, "timeout_seconds": 1}
                    stream = watch_inbox(SimpleNamespace(caller="bob", argument=args.get))
                    with closing(stream):
                        return next(stream)[0]

                cursor = mailbox("")["cursor"]
                async with _business_browser(app, paper_id) as tab:
                    control.send({"configuration": configuration, "paper": paper_id})
                    assert await asyncio.to_thread(control.poll, 15)
                    post_id = control.recv()
                    control.send([("token-usage", "snapshot", "")])
                    visible_a, visible_b = await asyncio.gather(through_barrier(alice), through_barrier(bob))
                    assert paper_id in visible_b["paper"]
                    assert post_id in visible_b["notice-board"]
                    assert post_id in visible_b["agent-conversation-index"]
                    assert post_id not in visible_a.get("agent-conversation-index", set())
                    assert paper._paper_run_record_by_job_id(paper_id, "fanout-run")["job_id"] == "fanout-run"
                    assert NoticeBoardBackend().get_post("bob", post_id)["post"]["title"] == "Shared event"
                    resumed = mailbox(cursor)
                    assert resumed["cursor"] != cursor
                    assert resumed["snapshot_required"] or mailbox_key(post_id) in resumed["keys"]
                    assert read_state.row(read_state.load("bob"), mailbox_key(post_id))["unread"]
                    await tab.wait_for_function("document.querySelector('output').textContent === 'fanout-run'")
                    await tab.evaluate("PortalEvents.close()")
                    await tab.locator("output").evaluate("(element) => element.textContent = ''")
                    await tab.evaluate("PortalEvents.connect()")
                    await tab.wait_for_function("document.querySelector('output').textContent === 'fanout-run'")
                return
            public = {"account_quota": {"current"}, "home_status": {"accounts", "scheduled"}}
            events = [("repo_files", REPO, ""), ("article_files", ARTICLE, ""),
                      ("article_comments", ARTICLE, ""), ("account_quota", "current", ""),
                      ("home_status", "accounts", ""), ("home_status", "scheduled", "", "lineage_123456789abc")]
            barrier = ("token-usage", "snapshot", "")
            control.send([*events, ("user_todos", "current", "alice"), barrier])
            visible_a, visible_b = await asyncio.gather(through_barrier(alice), through_barrier(bob))
            assert visible_a == {**public, "repo_files": {REPO}, "article_files": {ARTICLE},
                                 "article_comments": {ARTICLE}, "user_todos": {"current"}}
            assert visible_b == {"account_quota": {"current"}, "home_status": {"accounts"}}
            control.send([("home_status", "scheduled", "", "lineage_123456789abc", "resident_123456789abc"), barrier])
            assert await through_barrier(alice) == {}
            assert await through_barrier(bob) == {}
            permissions.deny("alice", "lineage_123456789abc", a="ListTriggerPaths")
            control.send([("home_status", "scheduled", "", "lineage_123456789abc", "", "ListTriggerPaths"),
                          ("home_status", "scheduled", "", "lineage_123456789abc", "", "unknown"), barrier])
            assert await through_barrier(alice) == {}
            assert await through_barrier(bob) == {}
            await alice.aclose()
            permissions.deny("alice", REPO)
            control.send([("repo_files", REPO, ""), barrier])
            assert await through_barrier(bob) == {}
            alice = await subscribe("a-session")
            streams.append(alice)
            control.send([("repo_files", REPO, ""), ("article_files", ARTICLE, ""),
                          ("user_todos", "current", ""), ("user_todos", "current", "ALICE"), barrier])
            assert await through_barrier(alice) == {"article_files": {ARTICLE}}
        finally:
            for stream in streams:
                await stream.aclose()
            fanout.close()


@asynccontextmanager
async def _business_browser(sse_app, paper_id):
    import socket
    import uvicorn
    from playwright.async_api import async_playwright
    from starlette.applications import Starlette
    from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse
    from starlette.routing import Route
    from management_portal.features.paper import store as paper
    from management_portal.web import asgi

    static = Path(asgi.__file__).resolve().parents[1] / "static"

    async def page(request):
        return HTMLResponse("""
            <output></output>
            <script>window.PortalCompatibility = {identifier: key => "native-test-" + key};</script>
            <script src="/events.js"></script><script src="/refresh.js"></script>
            <script>PortalRefreshCoordinator.watchContent("paper", () => "paper_123456789abc", async () => {
              document.querySelector("output").textContent = await (await fetch("/run")).text();
            });</script>""")

    async def script(request):
        name = {"/events.js": "portal_events.js", "/refresh.js": "portal_refresh_coordinator.js"}
        return FileResponse(static / name[request.url.path])

    async def run(request):
        assert request.cookies[session_cookie_name()] == "b-session"
        record = paper._paper_run_record_by_job_id(paper_id, "fanout-run")
        return PlainTextResponse(record.get("job_id", "empty"))

    app = Starlette(routes=[Route("/", page), Route("/events.js", script), Route("/refresh.js", script),
                            Route("/api/events", asgi.portal_events), Route("/run", run)])
    for key in ("resolve_browser_session", "realtime_lifecycle", "notification_fanout", "sse_payload_executor"):
        setattr(app.state, key, getattr(sse_app.state, key))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning", timeout_graceful_shutdown=2))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                try:
                    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
                    tab = await browser.new_page()
                    await tab.context.add_cookies([{"name": session_cookie_name(), "value": "b-session", "url": url}])
                    await tab.goto(url, wait_until="domcontentloaded")
                    await tab.wait_for_function("PortalEvents.isConnected() && document.querySelector('output').textContent === 'empty'")
                    yield tab
                finally:
                    await browser.close()
        finally:
            server.should_exit = True
            await serving


def test_browser_rereads_external_edits_on_change_and_reconnect(permissions, event_writer, tmp_path, monkeypatch):
    from management_portal.features.article import registry
    permissions.users("alice")
    permissions.place(Fact("article", ARTICLE))
    root = tmp_path / "article"
    root.mkdir()
    (root / "main.tex").write_text("initial")
    monkeypatch.setattr(registry, "_article_source_context", lambda rid: ({}, {}, root))
    asyncio.run(_browser_reads(event_writer, root))


async def _browser_reads(control, root):
    import socket
    import uvicorn
    from playwright.async_api import async_playwright
    from starlette.applications import Starlette
    from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse
    from starlette.routing import Route
    from management_portal.features.article import files
    from management_portal.web import asgi

    static = Path(asgi.__file__).resolve().parents[1] / "static"

    async def page(_):
        return HTMLResponse("""
        <output></output>
        <script>window.PortalCompatibility = {identifier: key => "native-test-" + key};</script>
        <script src="/static/portal_events.js"></script><script src="/static/portal_refresh_coordinator.js"></script>
        <script>
        PortalRefreshCoordinator.watchContent("article_files", () => "article_123456789abc", async () => {
          document.querySelector("output").textContent = await (await fetch("/read")).text();
        });
        </script>""")

    async def script(request):
        name = request.path_params["name"]
        assert name in {"portal_events.js", "portal_refresh_coordinator.js"}
        return FileResponse(static / name)

    async def read(_):
        return PlainTextResponse(files.read_article_file(ARTICLE, "main.tex")["content"])

    app = Starlette(routes=[Route("/", page), Route("/api/events", asgi.portal_events),
                            Route("/read", read), Route("/static/{name}", script)])
    app.state.resolve_browser_session = {"a-session": "alice"}.get
    app.state.realtime_lifecycle = RealtimeConnectionLifecycle()
    fanout = app.state.notification_fanout = AsyncNotificationFanout(bus.get_notification_hub())
    fanout.start()
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()

    def observed(event):
        if event.subject == "portal.projection.changed.article_files." + ARTICLE:
            loop.call_soon_threadsafe(changed.set)

    stop = bus.get_notification_hub().subscribe(observed)
    try:
        with ThreadPoolExecutor(2) as executor, socket.socket() as sock:
            app.state.sse_payload_executor = executor
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning",
                                                   timeout_graceful_shutdown=2))
            serving = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch()
                    try:
                        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
                        context = await browser.new_context()
                        await context.add_cookies([{"name": session_cookie_name(), "value": "a-session", "url": url}])
                        tab = await context.new_page()
                        await tab.goto(url, wait_until="domcontentloaded")
                        await tab.wait_for_function("PortalEvents.isConnected()")
                        control.send(root)
                        await asyncio.wait_for(changed.wait(), 8)
                        await tab.wait_for_function("document.querySelector('output').textContent === 'initial'")
                        (root / "main.tex").write_text("while connected")
                        await tab.wait_for_function("document.querySelector('output').textContent === 'while connected'")
                        await tab.evaluate("PortalEvents.close()")
                        changed.clear()
                        (root / "main.tex").write_text("while disconnected")
                        await asyncio.wait_for(changed.wait(), 8)
                        assert await tab.locator("output").text_content() == "while connected"
                        await tab.evaluate("PortalEvents.connect()")
                        await tab.wait_for_function("document.querySelector('output').textContent === 'while disconnected'")
                    finally:
                        await browser.close()
            finally:
                server.should_exit = True
                await serving
    finally:
        stop()
        fanout.close()
