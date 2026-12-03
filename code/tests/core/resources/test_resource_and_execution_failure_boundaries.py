""":importance: P2

:module: workflow.wall
"""
from tests.support.security_http_support import session_headers, session_resolver
import asyncio
import json
import os
import threading
from types import SimpleNamespace
from unittest import mock

import pytest



def test_overflow_record_reaches_full_index_and_archive_recovery(monkeypatch, tmp_path):
    """文件监听溢出恢复被观察的索引和归档快照"""
    from management_portal.resources import knowledge_archive_projection as archive
    from management_portal.notifications import file_watch
    from management_portal.workbench.integration.resource_index_backend import IndexStore
    from management_portal.society_service.shared.resource_index_refresh import AdapterLayer

    layer = AdapterLayer(
        IndexStore(),
        [SimpleNamespace(name="knowledge", watch_directories=lambda: [tmp_path]),
         SimpleNamespace(name="projects", watch_directories=lambda: [])],
        start_worker=False,
    )
    assert layer._watch_roots() == [tmp_path]
    layer.request_refresh(["knowledge"], paths=["changed.md"])
    publisher = mock.Mock()
    monkeypatch.setattr(archive, "publish_local_projection_change", publisher)
    read_fd, write_fd = os.pipe()

    def init_descriptor(flags):
        return read_fd

    def add_watch(*args):
        raise AssertionError("No real filesystem watches are required")

    monkeypatch.setattr(
        file_watch.ctypes, "CDLL",
        lambda *args, **kwargs: SimpleNamespace(
            inotify_init1=init_descriptor, inotify_add_watch=add_watch,
        ),
    )

    def recover():
        layer._handle_file_overflow()
        archive._archive_overflow()
        watcher._stopped.set()

    watcher = file_watch.RecursiveFileChangeWatcher(
        [], lambda path: pytest.fail(f"Overflow is not a file change: {path}"), recover,
    )
    try:
        os.write(write_fd, watcher._EVENT.pack(-1, watcher._IN_Q_OVERFLOW, 0, 0))
        watcher._run()
        assert watcher.status()["last_error"] == ""
        assert set(layer._pending) == {"knowledge"}
        assert all(refresh.force and refresh.full for refresh in layer._pending.values())
        assert layer._queue.qsize() == 1
        publisher.assert_called_once_with(
            "knowledge-archive", "snapshot", fields=["filesystem-overflow"],
        )
        assert watcher._fd == -1
    finally:
        os.close(write_fd)
        layer.stop()


def test_missing_resource_socket_returns_503_without_stale_success(monkeypatch, tmp_path):
    """资源套接字缺失时返回 503 且不携带过期成功数据"""
    from management_portal.web import asgi
    from management_portal.web import web_resources
    from management_portal.resources.transport import ResourceServiceClient
    from tests.support.portal_asgi_test_support import _request, _response_body

    client = ResourceServiceClient(socket_path=tmp_path / "absent.sock", timeout=0.1)
    monkeypatch.setattr("management_portal.resources.get_resource_service", lambda: client)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: client)
    from types import SimpleNamespace
    app = SimpleNamespace(state=SimpleNamespace(resolve_browser_session=session_resolver("alice")))
    async def resolve():
        request = _request("/api/resources/resolve?address=resident_111111111111", headers=session_headers(), app=app)
        response = await asgi.portal_http(request)
        return response.status_code, json.loads(await _response_body(response))

    status, payload = asyncio.run(resolve())
    assert status == 503
    assert payload["code"] == "resource_service_unavailable"
    assert "resource" not in payload
    assert "record" not in payload


def test_business_submit_returns_before_blocked_work_and_deduplicates():
    """业务任务提交在工作阻塞前返回且相同任务不重复启动"""
    from management_portal.resources import business_tasks

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    task_id = "wall01-residual-isolated-blocked-submit"
    workers = []

    def blocked_work():
        workers.append(threading.current_thread())
        entered.set()
        try:
            assert release.wait(3)
        finally:
            finished.set()

    try:
        assert business_tasks.start(task_id, blocked_work) is True
        assert entered.wait(1)
        assert not finished.is_set()
        assert business_tasks.is_active(task_id)
        assert business_tasks.start(task_id, lambda: pytest.fail("duplicate worker")) is False
    finally:
        release.set()
        assert finished.wait(2)
        for worker in workers:
            worker.join(timeout=2)
            assert not worker.is_alive()
    assert not business_tasks.is_active(task_id)
