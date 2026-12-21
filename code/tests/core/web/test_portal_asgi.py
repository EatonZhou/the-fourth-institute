"""
:module: platform.core
"""
from __future__ import annotations

from tests.support.security_http_support import session_headers, session_resolver
from management_portal.web import local_terminal_backend
from management_portal.web.views import resident_workspace_adapter
from tests.support.portal_asgi_test_support import _browser_request, _request, _response_body
import asyncio
import io
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

import pytest


from management_portal.web import asgi, http_ui_state, http_timing
from management_portal.web import http_auth, http_instance, http_overview, web_accounts, web_read_caches, web_resources
from management_portal import permission_system
from management_portal.notifications import AsyncNotificationFanout, Notification, NotificationHub


async def _buffered_http(request):
    # Synchronous assertions consume the response in the request's event loop.
    # Streaming tests below retain the original iterator and its live loop.
    response = await asgi.portal_http(request)
    if not hasattr(response, 'body_iterator'):
        return response
    body = await _response_body(response)
    async def chunks():
        yield body
    response.body_iterator = chunks()
    return response


@pytest.mark.parametrize('scope,requires_snapshot', [('identity', True), ('runtime', False)])
def test_unreadable_resident_identity_revalidates_open_editors_without_disclosing_id(scope, requires_snapshot):
    """不可读 Resident 的身份变更要求快照重验而运行变更不要求，两者都不泄露 ID"""
    resident_id = 'resident_0123456789ab'
    notification = Notification(sequence=1, received_at=0, subject=f'portal.resident.changed.{resident_id}.{scope}', payload={})
    with mock.patch.object(permission_system, 'readable_ids', return_value=set()):
        payload = web_read_caches._portal_change_payload('viewer', [notification], {'resident'})
    assert payload['snapshot_required'] is requires_snapshot
    assert resident_id not in json.dumps(payload)






@pytest.mark.parametrize('custom_executor', [False, True])
@pytest.mark.parametrize('handler_error', [False, True])
def test_bridge_reports_separate_queue_and_handler_timing(custom_executor, handler_error):
    """每个响应携带 Web 排队和处理墙钟耗时，异常不泄露正文或丢失计时。"""
    async def exercise():
        executor = ThreadPoolExecutor(max_workers=1) if custom_executor else None
        ticks = iter([10.0, 12.0, 12.25])
        app = SimpleNamespace(state=SimpleNamespace(http_handler_executor=executor))

        def handler(request, body, stream):
            assert request.url.path == '/api/timing-probe'
            assert http_timing.timed_call('portal_conv_identity', lambda: 'authorized') == 'authorized'
            if handler_error:
                raise RuntimeError('private-handler-detail')
            stream.status = 200
            stream.headers = [(b'content-type', b'application/json'), (b'x-contract', b'preserved')]
            stream.start()
            stream.write(b'{"ok":true}')

        try:
            with mock.patch.object(asgi, 'time', SimpleNamespace(perf_counter=lambda: next(ticks))), \
                 mock.patch.object(http_timing, 'perf_counter', side_effect=[20.0, 20.125]), \
                 mock.patch.object(asgi, '_run_sync_handler', side_effect=handler):
                response = await asgi.portal_http(_request('/api/timing-probe', app=app))
                if not handler_error:
                    result = await _response_body(response)
            assert response.headers['server-timing'].startswith('portal_queue;dur=2000.000, portal_conv_identity;dur=125.000')
            if handler_error:
                assert 'portal_handler;dur=250.000' in response.headers['server-timing']
            if handler_error:
                assert response.status_code == 500
                assert b'private-handler-detail' not in response.body
            else:
                assert response.status_code == 200
                assert response.headers['x-contract'] == 'preserved'
                assert json.loads(result) == {'ok': True}
        finally:
            if executor:
                executor.shutdown(wait=True)

    asyncio.run(exercise())


def test_static_assets_remain_available_when_domain_http_pool_is_busy(isolated_portal_case):
    """业务 HTTP 线程池阻塞时脚本仍能加载，普通 API 保留原执行容量"""
    async def exercise():
        loop = asyncio.get_running_loop()
        handlers = ThreadPoolExecutor(max_workers=1)
        assets = ThreadPoolExecutor(max_workers=1)
        started, release = threading.Event(), threading.Event()

        def occupy_handler():
            started.set()
            release.wait()

        busy = loop.run_in_executor(handlers, occupy_handler)
        ordinary = None
        app = SimpleNamespace(state=SimpleNamespace(
            http_handler_executor=handlers, static_handler_executor=assets,
        ))
        try:
            while not started.is_set():
                await asyncio.sleep(0.001)
            with mock.patch.object(http_overview, '_portal_health_payload', return_value={'ok': True}):
                ordinary = asyncio.create_task(asgi.portal_http(_request('/api/health', app=app)))
                for method in ('GET', 'HEAD'):
                    response = await asyncio.wait_for(
                        asgi.portal_http(_request('/static/portal_events.js', method=method, app=app)),
                        timeout=2,
                    )
                    body = await _response_body(response)
                    assert response.status_code == 200
                    if method == 'GET':
                        assert b'PortalEvents' in body
                    assert not busy.done()
                    assert not ordinary.done(), 'ordinary APIs must not consume the asset pool'
                release.set()
                await busy
                response = await asyncio.wait_for(ordinary, timeout=2)
                assert json.loads(await _response_body(response)) == {'ok': True}
        finally:
            release.set()
            await busy
            if ordinary is not None and not ordinary.done():
                ordinary.cancel()
                await asyncio.gather(ordinary, return_exceptions=True)
            handlers.shutdown(wait=True, cancel_futures=True)
            assets.shutdown(wait=True, cancel_futures=True)

    with isolated_portal_case():
        asyncio.run(exercise())


def test_asgi_errors_use_portal_json_contract():
    """ASGI 的 413、403 和 405 错误使用 Portal JSON 错误格式"""
    async def exercise():
        with mock.patch.object(asgi, "MAX_REQUEST_BODY_BYTES", 2):
            too_large = await asgi.portal_http(_request("/api/upload", method="POST", body=b"abc"))
        with mock.patch.object(http_auth, "_get_page_api_actor", side_effect=PermissionError("credential revoked")):
            denied = await asgi.portal_events(_request("/api/events"))
        for response, status, code in (
            (too_large, 413, "operation.too_large"),
            (denied, 403, "operation.forbidden"),
        ):
            payload = json.loads(response.body)
            assert response.status_code == status
            assert payload["code"] == code
            assert payload["message"] == payload["error"]
            assert payload["http_status"] == status

        response = await asgi.portal_http(_request("/api/unknown", method="BREW"))
        assert response.status_code == 405
        assert json.loads(await _response_body(response))["code"] == "operation.method_not_allowed"

    asyncio.run(exercise())


def test_instruction_execution_continues_while_http_handlers_are_busy():
    """HTTP 处理线程占满时，指令执行仍在独立线程池中完成"""
    async def exercise():
        loop = asyncio.get_running_loop()
        http_executor = ThreadPoolExecutor(max_workers=1)
        instruction_executor = ThreadPoolExecutor(max_workers=1)
        started, release = threading.Event(), threading.Event()

        def blocking_http_handler():
            started.set()
            release.wait()

        busy = loop.run_in_executor(http_executor, blocking_http_handler)
        app = SimpleNamespace(state=SimpleNamespace(instruction_executor=instruction_executor))
        request = _request(
            '/api/instructions/execute', method='POST',
            body=json.dumps({'instruction': 'CreateUpload', 'arguments': {'purpose': 'chat_attachment'}}).encode(),
            app=app,
        )
        try:
            while not started.is_set():
                await asyncio.sleep(0.001)
            with mock.patch.object(asgi, '_instruction_principal', return_value=('alice', 'web')), \
                 mock.patch.object(asgi, '_same_origin', return_value=True), \
                 mock.patch('management_portal.hatg.routing.execute', return_value=SimpleNamespace(
                     status='committed', to_payload=lambda: {'status': 'committed', 'result': {'upload_id': 'test'}},
                 )):
                response = await asyncio.wait_for(asgi.instruction_execute(request), timeout=1)
            assert response.status_code == 200
            assert json.loads(response.body)['result']['upload_id'] == 'test'
            assert not busy.done()
        finally:
            release.set()
            await busy
            http_executor.shutdown(wait=True, cancel_futures=True)
            instruction_executor.shutdown(wait=True, cancel_futures=True)

    asyncio.run(exercise())


def test_asgi_bridge_preserves_json_response_contracts(subtests, isolated_portal_case):
    """ASGI 桥接用独立线程池分块输出响应，保持 JSON、HEAD、登录静态资源和事件流协议"""
    with subtests.test(contract='completed_response_progresses_while_handler_executor_is_full'), isolated_portal_case():
        async def saturated_handlers():
            loop = asyncio.get_running_loop()
            executor = ThreadPoolExecutor(max_workers=1)
            loop.set_default_executor(executor)
            started, release = threading.Event(), threading.Event()
            def blocking_handler():
                started.set()
                release.wait()
            busy = loop.run_in_executor(None, blocking_handler)
            while not started.is_set():
                await asyncio.sleep(0.001)
            payload = b'completed response' * 40000
            stream = asgi._ResponseStream(loop)
            def produce():
                stream.start()
                stream.write(payload)
                stream.finish()
            writer = threading.Thread(target=produce)
            writer.start()
            chunks = stream.chunks()
            try:
                first = await asyncio.wait_for(anext(chunks), timeout=1)
                assert first == payload[:256 * 1024]
                assert not busy.done()
                remainder = b''.join([chunk async for chunk in chunks])
                assert first + remainder == payload
                assert stream.closed.is_set()
            finally:
                release.set()
                await busy
                await chunks.aclose()
                writer.join(timeout=2)
                assert not writer.is_alive()
        asyncio.run(saturated_handlers())
    with subtests.test(contract='http_handlers_use_their_bounded_executor'), isolated_portal_case():
        async def isolated_handler_pool():
            loop = asyncio.get_running_loop()
            default_executor = ThreadPoolExecutor(max_workers=1)
            handler_executor = ThreadPoolExecutor(max_workers=1)
            loop.set_default_executor(default_executor)
            started, release = threading.Event(), threading.Event()

            def occupy_default_executor():
                started.set()
                release.wait()

            busy = loop.run_in_executor(None, occupy_default_executor)
            while not started.is_set():
                await asyncio.sleep(0.001)
            app = SimpleNamespace(
                state=SimpleNamespace(http_handler_executor=handler_executor)
            )
            try:
                with mock.patch.object(
                    http_overview,
                    '_portal_health_payload',
                    return_value={'ok': True, 'pool': 'handler'},
                ):
                    response = await asyncio.wait_for(
                        asgi.portal_http(_request('/api/health', app=app)),
                        timeout=1,
                    )
                    body = await _response_body(response)
                assert json.loads(body) == {'ok': True, 'pool': 'handler'}
                assert not busy.done()
            finally:
                release.set()
                await busy
                handler_executor.shutdown(wait=True, cancel_futures=True)

        asyncio.run(isolated_handler_pool())
    with subtests.test(contract='test_asgi_bridge_preserves_json_response'), isolated_portal_case() as case_path:
        request = _request('/api/health')
        with mock.patch.object(http_overview, '_portal_health_payload', return_value={'ok': True, 'transport': 'asgi'}):
            response = asyncio.run(_buffered_http(request))
            body = asyncio.run(_response_body(response))
        assert response.status_code == 200
        assert response.headers['content-type'] == 'application/json; charset=utf-8'
        assert b'"transport": "asgi"' in body
    with subtests.test(contract='test_asgi_bridge_preserves_head_authentication_without_a_body'), isolated_portal_case() as case_path:
        request = _request('/', method='HEAD')
        with mock.patch.object(http_auth, '_check_session', return_value=False):
            response = asyncio.run(_buffered_http(request))
            body = asyncio.run(_response_body(response))
        assert response.status_code == 302
        assert response.headers['location'] == '/login'
        assert 'last-modified' not in response.headers
        assert body == b''
    with subtests.test(contract='test_login_static_dependencies_are_available_without_a_session'), isolated_portal_case() as case_path:
        login_response = asyncio.run(_buffered_http(_request('/login')))
        login_body = asyncio.run(_response_body(login_response)).decode('utf-8')
        asset_paths = {path for path in re.findall('(?:href|src)="([^"]+)"', login_body) if path.startswith('/static/')}
        assert asset_paths
        for path in asset_paths:
            response = asyncio.run(_buffered_http(_request(path)))
            asyncio.run(_response_body(response))
            assert response.status_code == 200, path
            assert not response.headers['content-type'].startswith('text/html'), path
    with subtests.test(contract='test_asgi_events_wait_asynchronously_and_preserve_protocol'), isolated_portal_case() as case_path:
        async def exercise() -> None:
            hub = NotificationHub(max_items=32)
            fanout = AsyncNotificationFanout(hub)
            fanout.start()
            executor = ThreadPoolExecutor(max_workers=1)
            app = SimpleNamespace(state=SimpleNamespace(notification_fanout=fanout, sse_payload_executor=executor, realtime_lifecycle=asgi.RealtimeConnectionLifecycle()))
            request = _request('/api/events', app=app)
            with mock.patch.object(http_auth, '_get_session_username', return_value='alice'), mock.patch.object(asgi, 'ensure_notification_listener'), mock.patch.object(hub, 'wait', side_effect=AssertionError('sync wait used')), mock.patch.object(web_read_caches, '_portal_change_payload', return_value={'domains': ['resource'], 'changed': {'resource': ['skill-one']}, 'snapshot_required': False}):
                response = await asgi.portal_events(request)
                iterator = response.body_iterator
                assert await anext(iterator) == b'retry: 1500\n\n'
                ready = await anext(iterator)
                # Pages compare the Web start time to reload after a restart.
                assert b'event: portal-ready' in ready
                assert f'"server_started_at":{http_instance._SERVER_STARTED_AT}'.encode() in ready
                hub.publish('portal.resource.changed.skill.skill-one', {})
                change = await asyncio.wait_for(anext(iterator), timeout=1)
                assert b'event: portal-change' in change
                assert b'"domains":["resource"]' in change
                await iterator.aclose()
            fanout.close()
            executor.shutdown(wait=False, cancel_futures=True)
        asyncio.run(exercise())
    with subtests.test(contract='test_asgi_realtime_drain_closes_existing_and_rejects_new_streams'), isolated_portal_case() as case_path:
        async def exercise() -> None:
            hub = NotificationHub(max_items=32)
            fanout = AsyncNotificationFanout(hub)
            fanout.start()
            executor = ThreadPoolExecutor(max_workers=1)
            app = SimpleNamespace(state=SimpleNamespace(notification_fanout=fanout, sse_payload_executor=executor, realtime_lifecycle=asgi.RealtimeConnectionLifecycle()))
            subscription = fanout.subscribe()
            with mock.patch.object(http_auth, '_get_session_username', return_value='alice'), mock.patch.object(asgi, 'ensure_notification_listener'):
                open_stream = (await asgi.portal_events(_request('/api/events', app=app))).body_iterator
                await anext(open_stream)
                await anext(open_stream)
                waiting = asyncio.create_task(anext(open_stream))
                await asyncio.sleep(0)
                asgi.end_realtime_streams(app.state)
                with pytest.raises(StopAsyncIteration):
                    await asyncio.wait_for(waiting, timeout=0.5)
                rejected = await asgi.portal_events(_request('/api/events', app=app))
            assert app.state.realtime_lifecycle.accepting is False
            batch = await asyncio.wait_for(subscription.wait(10), timeout=0.1)
            assert batch is not None and batch.closed is True
            assert rejected.status_code == 503
            executor.shutdown(wait=False, cancel_futures=True)
        asyncio.run(exercise())
    with subtests.test(contract='test_asgi_realtime_drain_rejects_stream_that_has_not_started_iterating'), isolated_portal_case() as case_path:
        async def exercise() -> None:
            hub = NotificationHub(max_items=32)
            fanout = AsyncNotificationFanout(hub)
            fanout.start()
            executor = ThreadPoolExecutor(max_workers=1)
            lifecycle = asgi.RealtimeConnectionLifecycle()
            app = SimpleNamespace(state=SimpleNamespace(notification_fanout=fanout, sse_payload_executor=executor, realtime_lifecycle=lifecycle))
            with mock.patch.object(http_auth, '_get_session_username', return_value='alice'), mock.patch.object(asgi, 'ensure_notification_listener'):
                response = await asgi.portal_events(_request('/api/events', app=app))
                asgi.end_realtime_streams(app.state)
                with pytest.raises(StopAsyncIteration):
                    await anext(response.body_iterator)
            executor.shutdown(wait=False, cancel_futures=True)
        asyncio.run(exercise())


@pytest.mark.parametrize("name,reason,attempts,status", [
    ("ListProjects", "lineage.unavailable", 2, 200),
    ("GetProject", "owner", 2, 200),
    ("ListProjects", "lineage.busy", 1, 503),
    ("ListProjects", "operation.forbidden", 1, 403),
    ("CreateUpload", "lineage.unavailable", 1, 503),
    ("ListProjects", "resource.unavailable", 6, 503),
])
def test_instruction_reconnect(name, reason, attempts, status):
    from management_common.operation.errors import OperationError
    from management_portal.hatg.contracts import InstructionError, InstructionResult, failed_result, normalize_error

    if reason == "owner":
        error = InstructionError("instruction.owner_unavailable", "offline",
                                 details={"owner": "lineage"}, retryable=True)
    else:
        error = normalize_error(OperationError("offline", code=reason, retryable=True,
                                               http_status=403 if reason == "operation.forbidden" else 503))
    failure = failed_result("first", name, error)
    replies = [failure] * attempts
    if status == 200:
        replies[-1] = InstructionResult("second", name, "committed", result={"loaded": True})
    with mock.patch("management_portal.hatg.routing.execute", side_effect=replies) as execute, \
         mock.patch.object(asgi.asyncio, "sleep", new_callable=mock.AsyncMock) as pause:
        response = _refresh_instruction(name, {})
    assert response.status_code == status
    assert execute.call_count == attempts
    assert pause.await_count == attempts - 1
    if status == 200:
        assert json.loads(response.body)["result"]["loaded"]
    else:
        assert json.loads(response.body)["error"]["code"] == error.code


def _refresh_instruction(name, arguments, *, username="alice"):
    request = _browser_request(
        "/api/instructions/execute?actor=other-user", method="POST", username=username,
        headers={"Host": "testserver", "Origin": "http://testserver", "Content-Type": "application/json"},
        body=json.dumps({"instruction": name, "arguments": arguments}).encode(),
    )
    return asyncio.run(asgi.instruction_execute(request))


def test_usage_routes_use_authenticated_actor(subtests, isolated_portal_case):
    """用量查询和显式刷新都取登录身份，未登录时不查询。"""
    for refresh in (False, True):
        for authenticated in (True, False):
            with subtests.test(refresh=refresh, authenticated=authenticated), isolated_portal_case():
                actor = "alice" if authenticated else None
                snapshot = {"snapshot_version": 7, "actor": "alice", "refreshing": False}
                with mock.patch.object(web_read_caches.agent_status_backend, "get_token_usage_summary",
                                       return_value=snapshot) as usage:
                    if refresh:
                        response = _refresh_instruction("GetAgentUsageSummary", {"refresh": True}, username=actor)
                        payload = json.loads(response.body).get("result")
                    else:
                        request = _browser_request("/api/agent-status/usage?actor=other-user", username=actor)
                        response = asyncio.run(_buffered_http(request))
                        body = asyncio.run(_response_body(response))
                        payload = json.loads(body) if response.status_code == 200 else None
                if authenticated:
                    assert response.status_code == 200
                    assert payload == snapshot
                    if refresh:
                        usage.assert_called_once_with("alice", force_refresh=True)
                    else:
                        usage.assert_called_once_with("alice")
                else:
                    assert response.status_code in {302, 401}
                    usage.assert_not_called()


def test_asgi_bridge_preserves_proxy_validated_scheme_for_origin_checks_contracts(monkeypatch, subtests, isolated_portal_case):
    """ASGI 桥接按代理确认的 https 协议做同源检查，超大请求在分发前返回 413"""
    with subtests.test(contract='test_asgi_bridge_preserves_proxy_validated_scheme_for_origin_checks'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            monkeypatch.setattr(local_terminal_backend, 'open_terminal', lambda *_args, **_kwargs: {'ok': True})
            payload = json.dumps({'device_id': 'device', 'session_id': 'session'}).encode()
            from types import SimpleNamespace
            app = SimpleNamespace(state=SimpleNamespace(resolve_browser_session=session_resolver("tester")))
            request = _request('/api/terminal/start', method='POST', body=payload, app=app)
            request.scope.update({'scheme': 'https', 'client': ('192.168.125.167', 54321), 'headers': [(b'cookie', session_headers()['Cookie'].encode()), (b'host', b'192.168.115.204'), (b'origin', b'https://192.168.115.204'), (b'x-forwarded-proto', b'https'), (b'content-type', b'application/json'), (b'content-length', str(len(payload)).encode())]})
            response = asyncio.run(_buffered_http(request))
            body = asyncio.run(_response_body(response))
            assert response.status_code == 200
            assert json.loads(body) == {'ok': True}
    with subtests.test(contract='test_asgi_bridge_rejects_oversized_request_before_dispatch'), isolated_portal_case() as case_path:
        with monkeypatch.context() as monkeypatch:
            monkeypatch.setattr(asgi, 'MAX_REQUEST_BODY_BYTES', 4)
            request = _request('/login', method='POST', body=b'12345')
            response = asyncio.run(_buffered_http(request))
            assert response.status_code == 413


def test_asgi_events_replace_a_stalled_payload_with_snapshot_recovery() -> None:
    """事件流计算变更负载超时时，改发要求快照恢复的 portal-change 事件"""
    async def exercise() -> None:
        hub = NotificationHub(max_items=32)
        fanout = AsyncNotificationFanout(hub)
        fanout.start()
        executor = ThreadPoolExecutor(max_workers=1)
        app = SimpleNamespace(
            state=SimpleNamespace(
                notification_fanout=fanout,
                sse_payload_executor=executor,
                realtime_lifecycle=asgi.RealtimeConnectionLifecycle(),
            )
        )
        request = _request("/api/events?resident_ids=resident_late", app=app)
        release_payload = threading.Event()

        def stalled_payload(*_args) -> dict:
            release_payload.wait(timeout=1)
            return {
                "domains": ["resident"],
                "changed": {"resident": ["resident_late"]},
                "snapshot_required": False,
            }

        with (
            mock.patch.object(http_auth, "_get_session_username", return_value="alice"),
            mock.patch.object(asgi, "ensure_notification_listener"),
            mock.patch.object(web_read_caches, "_portal_change_payload", side_effect=stalled_payload),
            mock.patch.object(asgi, "SSE_PAYLOAD_TIMEOUT_SECONDS", 0.01),
        ):
            response = await asgi.portal_events(request)
            iterator = response.body_iterator
            assert await anext(iterator) == b"retry: 1500\n\n"
            assert b"event: portal-ready" in await anext(iterator)
            hub.publish("portal.resident.changed.resident_late.conversation", {})
            change = await asyncio.wait_for(anext(iterator), timeout=1)
            assert b"event: portal-change" in change
            assert b'"snapshot_required":true' in change
            release_payload.set()
            await iterator.aclose()
        fanout.close()
        executor.shutdown(wait=True, cancel_futures=True)

    asyncio.run(exercise())


def test_portal_routes_and_api_errors_share_http_contract(monkeypatch, isolated_portal_case):
    """Portal 路由和 API 的未登录、不存在、跨源错误统一返回 JSON 错误码"""
    with isolated_portal_case():
        async def call(path, *, method="GET", body=b"", headers=None, username="alice"):
            response = await asgi.portal_http(_browser_request(path, method=method, body=body, headers=headers, username=username))
            return response.status_code, json.loads(await _response_body(response))

        status, payload = asyncio.run(call("/api/agent-workbench/favorites", username=None))
        assert (status, payload["code"]) == (401, "operation.unauthenticated")

        monkeypatch.setattr('management_portal.resources.principal_favorites.project_favorite_statuses',
                            lambda actor, payload, forget=None: {"actor": actor, "favorites": []})
        status, payload = asyncio.run(call("/api/agent-workbench/favorites"))
        assert (status, payload) == (200, {"actor": "alice", "favorites": []})

        status, payload = asyncio.run(call("/api/unknown-route"))
        assert (status, payload["code"]) == (404, "operation.not_found")

        monkeypatch.setattr('management_portal.resources.principal_favorites.project_favorite_statuses',
                            lambda actor, payload, forget=None: (_ for _ in ()).throw(KeyError("missing favorite")))
        status, payload = asyncio.run(call("/api/agent-workbench/favorites"))
        assert (status, payload["code"]) == (404, "operation.not_found")

        status, payload = asyncio.run(call(
            "/api/ui-state/associations/put", method="POST", body=b"{}",
            headers={"Origin": "https://foreign.example"},
        ))
        assert (status, payload["code"]) == (403, "operation.forbidden")

        stored = []
        monkeypatch.setattr('management_portal.identity.presentation_store.get_portal_ui_state_store', lambda: type("Store", (), {
            "put": staticmethod(lambda actor, namespace, key, value: stored.append(actor) or {"key": key, "value": value}),
        })())
        posted = json.dumps({"namespace": "tests", "key": "one", "value": {"visible": True}}).encode()
        status, payload = asyncio.run(call(
            "/api/ui-state/associations/put", method="POST", body=posted,
            headers={"content-type": "application/json", "content-length": str(len(posted))},
        ))
        assert (status, payload["association"]["key"], stored) == (200, "one", ["alice"])


def test_portal_pages_routes_preserve_redirects_actor_and_admin_access(monkeypatch, isolated_portal_case):
    """页面路由保持旧地址重定向和登录用户身份，未授权访问管理页返回 403"""
    with isolated_portal_case():
        async def call(path):
            response = await asgi.portal_http(_browser_request(path))
            return response.status_code, response.headers, await _response_body(response)

        status, headers, _ = asyncio.run(call("/workbenches/create?source=tests"))
        assert (status, headers["location"]) == (
            302, "/workbenches?source=tests&panel=studio",
        )

        status, headers, _ = asyncio.run(call("/workbenches/edit?id=workbench_example"))
        assert (status, headers["location"]) == (
            302, "/workbenches?id=workbench_example&panel=settings",
        )

        status, headers, body = asyncio.run(call("/"))
        assert status == 200 and headers["content-type"].startswith("text/html") and body

        monkeypatch.setattr(
            resident_workspace_adapter, "get_workspace",
            lambda actor, surface, key, context: {
                "actor": actor, "surface": surface, "key": key, "context": context,
            },
        )
        status, _, body = asyncio.run(call("/chat-workspace/api/session?surface=paper&workspace_key=paper%3Aone&paper_id=one"))
        assert status == 200
        assert json.loads(body) == {
            "actor": "alice", "surface": "paper", "key": "paper:one",
            "context": {"paper_id": "one"},
        }

        monkeypatch.setattr(web_resources, "_resource_portal_location", lambda address, actor: f"/resource?address={address}&actor={actor}")
        for path in (
            "/r/repo_0123456789ab",
            "/resource?address=repo_0123456789ab",
            "/repo_0123456789ab",
        ):
            status, headers, _ = asyncio.run(call(path))
            assert (status, headers["location"]) == (
                302, "/resource?address=repo_0123456789ab&actor=alice",
            ), path

        monkeypatch.setattr(web_accounts, "_require_authenticated_actor", lambda actor: (_ for _ in ()).throw(PermissionError("authentication required")))
        status, _, body = asyncio.run(call("/portal-management"))
        assert (status, json.loads(body)["error"]) == (403, "authentication required")


def test_ui_association_routes_use_actor_and_http_error_contract(monkeypatch, isolated_portal_case):
    """UI 关联路由按登录用户读写，参数错误返回 400，存储故障返回 500 且不泄露细节"""
    with isolated_portal_case():
        store = SimpleNamespace(
            list=lambda actor, namespace: [{"actor": actor, "namespace": namespace}],
            put=lambda actor, namespace, key, value: {
                "actor": actor, "namespace": namespace, "key": key, "value": value,
            },
        )
        monkeypatch.setattr(http_ui_state.portal_ui_state, "get_portal_ui_state_store", lambda: store)

        async def call(path, *, method="GET", body=b""):
            headers = {"content-type": "application/json", "content-length": str(len(body))} if body else None
            response = await asgi.portal_http(_browser_request(path, method=method, body=body, headers=headers))
            return response.status_code, json.loads(await _response_body(response))

        status, payload = asyncio.run(call("/api/ui-state/associations?namespace=fixture.surface"))
        assert (status, payload) == (
            200, {"namespace": "fixture.surface", "items": [{"actor": "alice", "namespace": "fixture.surface"}]},
        )

        body = json.dumps({"namespace": "fixture.surface", "key": "one", "value": 2}).encode()
        status, payload = asyncio.run(call("/api/ui-state/associations/put", method="POST", body=body))
        assert (status, payload["association"]["actor"], payload["association"]["value"]) == (200, "alice", 2)

        monkeypatch.setattr(store, "list", lambda *_args: (_ for _ in ()).throw(ValueError("invalid namespace")))
        status, payload = asyncio.run(call("/api/ui-state/associations?namespace=bad"))
        assert (status, payload["code"]) == (400, "operation.invalid")

        monkeypatch.setattr(
            http_ui_state.portal_ui_state, "get_portal_ui_state_store",
            lambda: (_ for _ in ()).throw(RuntimeError("private storage details")),
        )
        status, payload = asyncio.run(call("/api/ui-state/associations?namespace=fixture.surface"))
        assert (status, payload["code"], payload["error"]) == (
            500, "operation.failed", "UI association storage is unavailable."
        )
        assert "private storage details" not in json.dumps(payload)


def test_agent_status_routes_preserve_actor_refresh_and_account_errors(monkeypatch, isolated_portal_case):
    """Agent 状态路由按登录用户返回数据，refresh 参数触发刷新，旧账户控制 URL 返回 404"""
    with isolated_portal_case():
        from management_portal.web import web_clients
        monkeypatch.setattr(web_read_caches, "_cached_agent_status_summary", lambda actor: {"actor": actor, "cached": True})
        monkeypatch.setattr(web_read_caches, "_cached_active_agents", lambda actor: {"actor": actor, "active": []})
        schedule_reads = []
        def scheduled(actor, *, fresh, refresh):
            schedule_reads.append((actor, fresh, refresh))
            return {"actor": actor, "items": []}
        monkeypatch.setattr(web_read_caches, "_cached_scheduled_triggered_status", scheduled)
        monkeypatch.setattr(
            web_read_caches.agent_status_backend, "get_agent_status_summary",
            lambda actor, force_refresh=False: {"actor": actor, "refreshed": force_refresh},
        )
        monkeypatch.setattr(
            web_read_caches.agent_status_backend, "get_token_usage_summary",
            lambda actor, force_refresh=False: {"actor": actor, "refreshed": force_refresh},
        )
        monkeypatch.setattr(web_clients, "resident_api", SimpleNamespace(
            get_account_resident_summary=lambda account_id, *, actor, **options: {"account_id": account_id, "actor": actor, **options},
        ))

        async def call(path, *, method="GET", payload=None):
            body = json.dumps(payload).encode() if payload is not None else b""
            headers = {"content-type": "application/json", "content-length": str(len(body))} if body else None
            response = await asgi.portal_http(_browser_request(path, method=method, body=body, headers=headers))
            return response.status_code, json.loads(await _response_body(response))

        assert asyncio.run(call("/api/agent-status")) == (200, {"actor": "alice", "cached": True})
        assert asyncio.run(call("/api/agent-status/usage")) == (200, {"actor": "alice", "refreshed": False})
        assert asyncio.run(call("/api/agent-status/active-agents")) == (200, {"actor": "alice", "active": []})
        assert asyncio.run(call("/api/agent-status/scheduled-triggered")) == (200, {"actor": "alice", "items": []})
        assert schedule_reads == [("alice", False, False)]
        assert asyncio.run(call("/api/agent-status/scheduled-triggered?refresh=1")) == (200, {"actor": "alice", "items": []})
        assert schedule_reads[-1] == ("alice", False, True)
        assert asyncio.run(call("/api/agent-status/background-agents"))[0] == 404
        assert asyncio.run(call("/api/agent-status/account-residents?account_id=account-1")) == (
            200, {"account_id": "account-1", "actor": "alice"}
        )
        assert asyncio.run(call("/api/agent-status/account-residents?account_id=api-1&account_scope=model_api")) == (
            200, {"account_id": "api-1", "actor": "alice", "account_scope": "model_api"}
        )
        refresh = _refresh_instruction("RefreshAgentStatusSummary", {})
        assert refresh.status_code == 200
        assert json.loads(refresh.body)["result"] == {"actor": "alice", "refreshed": True}

        # Account intake and scheduler changes are instructions (SetIntakeOpen with open,
        # UpdateProviderAccount); their old URLs are gone.
        for path in ("/api/agent-status/account-open-residents", "/api/agent-status/account-close-residents",
                     "/api/agent-status/account-scheduler-settings"):
            status, result = asyncio.run(call(path, method="POST", payload={"account_id": "account-1"}))
            assert (status, result["code"]) == (404, "operation.not_found"), path


@pytest.mark.parametrize("selected", [False, True])
def test_resident_detail_subscription_filters_before_fanout_and_keeps_read_permissions(selected):
    """Resident 事件流在分发前按订阅和读权限过滤，不推送无权 Resident 和大块活动输出"""
    async def exercise():
        visible_id = "resident_111111111111"
        other_id = "resident_222222222222"
        private_id = "resident_333333333333"
        hub = NotificationHub(max_items=512)
        fanout = AsyncNotificationFanout(hub)
        fanout.start()
        executor = ThreadPoolExecutor(max_workers=1)
        app = SimpleNamespace(state=SimpleNamespace(
            notification_fanout=fanout,
            sse_payload_executor=executor,
            realtime_lifecycle=asgi.RealtimeConnectionLifecycle(),
        ))
        requested = f"{visible_id},{private_id}" if selected else ""
        request = _request(f"/api/events?domains=resident&resident_ids={requested}", app=app)
        with (
            mock.patch.object(http_auth, "_get_session_username", return_value="viewer"),
            mock.patch.object(asgi, "ensure_notification_listener"),
            mock.patch.object(permission_system, "readable_ids", side_effect=lambda instruction, parameter, identifiers, **kw: set(identifiers) & {visible_id, other_id}),
        ):
            response = await asgi.portal_events(request)
            iterator = response.body_iterator
            await anext(iterator)
            await anext(iterator)

            def publish(resident_id, event_type, payload):
                hub.publish(f"portal.resident.changed.{resident_id}.conversation", {
                    "kind": "conversation_event",
                    "event": {"resident_id": resident_id, "event_type": event_type, "cursor": 8, "payload": payload},
                })

            for _ in range(100):
                publish(other_id, "resident.activities.changed", {"activities": ["tool output" * 1000]})
            publish(visible_id, "conversation.message.appended", {"message": {"text": "selected chat"}})
            publish(private_id, "conversation.message.appended", {"message": {"text": "private chat"}})
            publish(other_id, "resident.state.changed", {"state": {"work_state": "running"}})
            chunk = await asyncio.wait_for(anext(iterator), timeout=2)
            payload = json.loads(chunk.decode().split("data: ", 1)[1])
            assert payload["snapshot_required"] is False
            assert {event["resident_id"] for event in payload["resident_events"]} == (
                {visible_id, other_id} if selected else {other_id}
            )
            assert b"tool output" not in chunk
            assert b"private chat" not in chunk
            assert len(chunk) < 2000
            await iterator.aclose()
        fanout.close()
        executor.shutdown(wait=True, cancel_futures=True)

    asyncio.run(exercise())


def test_asgi_lifespan_owns_background_services(isolated_portal_case):
    """Web 的 lifespan 启动各 Feature 的后台工作，停止时结束实时事件流、停止后台工作并关闭通知"""
    with isolated_portal_case():
        # Features start their background work with Web (``web.lifespan``); a returned stop runs when Web stops.
        feature_stop = mock.Mock()
        with_stop, without_stop = mock.Mock(return_value=feature_stop), mock.Mock(return_value=None)
        installed = {'web.lifespan': (('wall', with_stop), ('test_framework', without_stop))}
        # Other hooks keep the installed features: the Web instruction kernel the
        # lifespan may start needs the features' instruction handlers.
        real_contributions = asgi.contributions

        async def exercise() -> None:
            with mock.patch.object(asgi, 'close_notifications') as close, mock.patch.object(
                    asgi, 'contributions',
                    lambda hook: installed[hook] if hook in installed else real_contributions(hook)):
                async with asgi.lifespan(asgi.app):
                    with_stop.assert_called_once_with()
                    without_stop.assert_called_once_with()
                    feature_stop.assert_not_called()
                    assert isinstance(asgi.app.state.notification_fanout, AsyncNotificationFanout)
                    assert asgi.app.state.realtime_lifecycle.accepting
                assert not asgi.app.state.realtime_lifecycle.accepting
                feature_stop.assert_called_once_with()
                close.assert_called_once_with()
        asyncio.run(exercise())


def test_asgi_realtime_drain_expires_inflight_payload_before_returning_event() -> None:
    """实时排空让正在计算负载的事件流直接结束，不再发出该事件"""
    async def exercise() -> None:
        hub = NotificationHub(max_items=32)
        fanout = AsyncNotificationFanout(hub)
        fanout.start()
        executor = ThreadPoolExecutor(max_workers=1)
        payload_started = asyncio.Event()
        release_payload = asyncio.Event()
        loop = asyncio.get_running_loop()

        def blocked_payload(*_args, **_kwargs):
            loop.call_soon_threadsafe(payload_started.set)
            asyncio.run_coroutine_threadsafe(
                release_payload.wait(), loop
            ).result(timeout=2)
            return {
                "domains": ["resource"],
                "changed": {"resource": ["skill-one"]},
                "snapshot_required": False,
            }

        app = SimpleNamespace(
            state=SimpleNamespace(
                notification_fanout=fanout,
                sse_payload_executor=executor,
                realtime_lifecycle=asgi.RealtimeConnectionLifecycle(),
            )
        )
        with (
            mock.patch.object(http_auth, "_get_session_username", return_value="alice"),
            mock.patch.object(asgi, "ensure_notification_listener"),
            mock.patch.object(web_read_caches, "_portal_change_payload", side_effect=blocked_payload),
        ):
            response = await asgi.portal_events(_request("/api/events", app=app))
            iterator = response.body_iterator
            await anext(iterator)
            await anext(iterator)
            hub.publish("portal.resource.changed.skill.skill-one", {})
            pending_change = asyncio.create_task(anext(iterator))
            await asyncio.wait_for(payload_started.wait(), timeout=1)

            asgi.end_realtime_streams(app.state)

            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(pending_change, timeout=0.2)
            release_payload.set()
        executor.shutdown(wait=True, cancel_futures=True)

    asyncio.run(exercise())


def test_independent_api_routes_answer_with_no_store_unless_they_choose_a_policy():
    """独立 API 路由的成功和错误响应默认 no-store，路由自选的缓存策略保留"""
    from starlette.responses import JSONResponse, Response

    async def answer(_request):
        return JSONResponse({"status": "committed"})

    async def fail(_request):
        raise PermissionError("denied")

    async def chosen(_request):
        return Response(b"x", headers={"Cache-Control": "private, max-age=300"})

    async def exercise():
        results = []
        for endpoint in (answer, fail, chosen):
            response = await asgi._independent_api_error_boundary(endpoint)(_request("/api/instructions/execute", method="POST"))
            results.append((response.status_code, response.headers.get("cache-control")))
        return results

    assert asyncio.run(exercise()) == [(200, "no-store"), (403, "no-store"), (200, "private, max-age=300")]
    wrapped = {route.path: route.endpoint.__wrapped__ for route in asgi.app.routes if hasattr(route.endpoint, "__wrapped__")}
    assert wrapped["/api/instructions/execute"] is asgi.instruction_execute
