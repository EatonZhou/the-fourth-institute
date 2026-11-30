"""Request identity and bounded streaming across the actual Web adapters.

:module: platform.core
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest

from management_portal.web import asgi, http_auth, http_responses
from management_portal.identity.portal_session_auth import session_cookie_name
from tests.support.portal_asgi_test_support import _request, _response_body


def test_request_identity_is_shared_by_direct_and_bridge_entries(monkeypatch):
    observed = []
    users = {'valid': 'alice'}
    def resolve(token):
        observed.append(token)
        return users.get(token)
    app = SimpleNamespace(state=SimpleNamespace(resolve_browser_session=resolve))
    def request():
        return _request('/api/probe', app=app, headers={'Cookie': f'{session_cookie_name()}=valid', 'Host': 'portal.test', 'Origin': 'http://portal.test'})
    handled = []
    def handler(self):
        handled.append(self)
        http_responses._serve_json(self, 200, {'actor': http_auth._get_session_username(self)})
    monkeypatch.setattr(asgi.portal.Handler, 'do_GET', handler)
    async def run():
        first = request()
        assert asgi._instruction_principal(first) == ('alice', 'web')
        users.clear()
        assert asgi._same_origin(first)
        assert b'alice' in await _response_body(await asgi.portal_http(first))
        assert handled == [asgi._http_request(first)]
        assert observed == ['valid']
        assert asgi._instruction_principal(request()) == ('', '')
        assert observed == ['valid', 'valid'], 'a new request revalidates revocation'
    asyncio.run(run())


@pytest.mark.parametrize('dedicated', [False, True])
def test_headers_and_first_chunk_arrive_before_handler_finishes(monkeypatch, dedicated):
    release = threading.Event()
    def handler(self):
        self.send_response(200); self.send_header('Content-Type', 'text/plain'); self.end_headers()
        self.wfile.write(b'first\n')
        assert release.wait(5)
        self.wfile.write(b'last\n')
    monkeypatch.setattr(asgi.portal.Handler, 'do_GET', handler)
    async def run():
        pool = ThreadPoolExecutor(1) if dedicated else None
        app = SimpleNamespace(state=SimpleNamespace(http_handler_executor=pool))
        try:
            response = await asyncio.wait_for(asgi.portal_http(_request('/probe', app=app)), 2)
            assert await asyncio.wait_for(anext(response.body_iterator), 2) == b'first\n'
            assert not release.is_set()
            release.set()
            assert await _response_body(response) == b'last\n'
        finally:
            release.set()
            if pool: await asyncio.to_thread(pool.shutdown)
    asyncio.run(run())


def test_cancelled_wait_keeps_body_until_worker_finishes(monkeypatch):
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    bodies, received = [], []
    def handler(self):
        bodies.append(self.rfile); entered.set()
        assert release.wait(5)
        received.append(self.rfile.read())
        self.send_response(200); self.end_headers()
        done.set()
    monkeypatch.setattr(asgi.portal.Handler, 'do_POST', handler)
    async def run():
        task = asyncio.create_task(asgi.portal_http(_request('/probe', method='POST', body=b'original-input')))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
            assert not bodies[0].closed
        finally:
            release.set()
        assert await asyncio.to_thread(done.wait, 2)
        for _ in range(100):
            if bodies[0].closed: break
            await asyncio.sleep(.01)
        assert bodies[0].closed
        assert received == [b'original-input']
    asyncio.run(run())


def test_disconnect_releases_backpressured_writer(monkeypatch):
    done = threading.Event()
    writes = []
    def handler(self):
        self.send_response(200); self.end_headers()
        try:
            for index in range(100):
                self.wfile.write(b'x' * (256 * 1024)); writes.append(index)
        finally: done.set()
    monkeypatch.setattr(asgi.portal.Handler, 'do_GET', handler)
    async def run():
        response = await asgi.portal_http(_request('/probe'))
        await anext(response.body_iterator)
        await asyncio.sleep(.1)
        assert len(writes) < 100, 'the producer must wait for the consumer'
        await response.body_iterator.aclose()
        assert await asyncio.to_thread(done.wait, 2)
    asyncio.run(run())


def test_failure_after_headers_cannot_append_a_second_http_reply(monkeypatch):
    def handler(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'partial')
        raise RuntimeError('private detail')
    monkeypatch.setattr(asgi.portal.Handler, '_do_GET', handler)
    async def run():
        response=await asgi.portal_http(_request('/api/probe'))
        assert response.status_code==200
        assert await anext(response.body_iterator)==b'partial'
        with pytest.raises(RuntimeError, match='Cannot replace'):
            await anext(response.body_iterator)
    asyncio.run(run())
