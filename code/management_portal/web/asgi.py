from __future__ import annotations

from management_common.feature_contributions import contributions
from management_common.runtime_configuration import configuration

import asyncio
import logging
import re
import json
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import threading
import time
from contextlib import aclosing, asynccontextmanager, suppress
from email.message import Message
from functools import partial, wraps
from itertools import islice
from pathlib import Path
from types import SimpleNamespace
from typing import AsyncIterator, Awaitable, Callable

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from ..runtime.portal_changes import ChangeSubscription
from . import serve_management_portal as portal
from . import http_auth, http_instance, http_responses, web_read_caches; from .views import resident_sidebar_backend
from .http_errors import exception_http_error, failure_frames, normalize_json_error
from .http_timing import capture_timings
from management_common.tasks import runtime as business_tasks_runtime
from ..notifications import AsyncNotificationFanout, RealtimeConnectionLifecycle, close_notifications, ensure_notification_listener, get_notification_hub


LOGGER = logging.getLogger(__name__)

def renew_open_repos(actor, repo_ids):
    from .. import permission_system
    from ..notifications.content_files import publish_open_repos

    publish_open_repos(permission_system.permitted_ids(actor, "ResolveResource", "address", repo_ids))


MAX_REQUEST_BODY_BYTES = 520 * 1024 * 1024
SPOOL_MEMORY_BYTES = 2 * 1024 * 1024
SSE_HEARTBEAT_SECONDS = 10.0
SSE_PAYLOAD_TIMEOUT_SECONDS = 24.0
SSE_PAYLOAD_WORKERS = 4
SSE_SUBSCRIBER_QUEUE_SIZE = 64
def http_handler_workers():
    return max(
        16,
        int(configuration().option('PORTAL_HTTP_HANDLER_WORKERS')),
    )
INSTRUCTION_HANDLER_WORKERS = 16
STATIC_HANDLER_WORKERS = 4


def _json_error(status: int, message: str, **fields: object) -> JSONResponse:
    return JSONResponse(normalize_json_error(status, {"error": message, **fields}), status_code=status)


class _ResponseStream:
    """Bounded bridge from a synchronous writer to an ASGI body consumer."""

    def __init__(self, loop):
        self.loop = loop
        self.status = 500
        self.headers = []
        self.ready = loop.create_future()
        self.queue = asyncio.Queue(maxsize=4)
        self.closed = threading.Event()
        self.started = False

    def start(self):
        self.started = True
        self.loop.call_soon_threadsafe(self.ready.set_result, None)

    def _put(self, value):
        if self.closed.is_set():
            raise BrokenPipeError("HTTP consumer disconnected")
        pending = asyncio.run_coroutine_threadsafe(self.queue.put(value), self.loop)
        while True:
            try:
                return pending.result(timeout=0.1)
            except FutureTimeoutError:
                if self.closed.is_set():
                    pending.cancel()
                    raise BrokenPipeError("HTTP consumer disconnected") from None

    def write(self, data):
        if not self.started:
            raise RuntimeError("Response body precedes headers")
        for offset in range(0, len(data), 256 * 1024):
            self._put(bytes(data[offset:offset + 256 * 1024]))
        return len(data)

    def flush(self):
        return None

    def finish(self, error=None):
        if not self.started:
            error = error or RuntimeError("Portal handler completed without an HTTP response")
            self.loop.call_soon_threadsafe(self.ready.set_exception, error)
        elif not self.closed.is_set():
            try:
                self._put(error)
            except BrokenPipeError:
                pass

    async def chunks(self):
        try:
            while True:
                chunk = await self.queue.get()
                if chunk is None:
                    return
                if isinstance(chunk, BaseException):
                    raise chunk
                yield chunk
        finally:
            self.closed.set()


class _ASGIHandler(portal.Handler):
    """Adapt the existing request dispatcher without serializing HTTP headers."""

    def send_response_only(self, code, message=None):
        if self.wfile.started:
            raise RuntimeError("Cannot replace a started HTTP response")
        self.wfile.status = int(code)

    def send_header(self, keyword, value):
        if keyword.lower() not in {"connection", "transfer-encoding"}:
            self.wfile.headers.append((keyword.lower().encode("latin-1"), str(value).encode("latin-1")))
            if sum(len(k) + len(v) + 4 for k, v in self.wfile.headers) > 64 * 1024:
                raise RuntimeError("Portal response headers exceed 64 KiB")

    def end_headers(self):
        self.wfile.start()


class _BridgeResponse(StreamingResponse):
    def __init__(self, stream):
        super().__init__(stream.chunks(), status_code=stream.status)
        self.raw_headers = stream.headers
        self.stream = stream

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Also covers disconnect before the body's first iteration.
            self.stream.closed.set()


def _request_headers(request: Request) -> Message:
    headers = Message()
    for name, value in request.headers.raw:
        headers.add_header(
            name.decode("latin-1"),
            value.decode("latin-1"),
        )
    return headers


def _http_request(request: Request):
    """Adapt the request once for authentication, media and sync dispatch."""
    handler = getattr(request, "_portal_http_handler", None)
    if handler is None:
        handler = _ASGIHandler.__new__(_ASGIHandler)
        handler.command = request.scope.get("method", "").upper()
        # Identity-only adapters can supply a scope with just headers.
        handler.path = ""
        if "path" in request.scope:
            handler.path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        handler.headers = _request_headers(request)
        handler._asgi_request_scheme = request.scope.get("scheme", "http")
        handler.client_address = request.scope.get("client") or ("127.0.0.1", 0)
        state = getattr(request.scope.get("app"), "state", None)
        http_auth.bind_request_identity(handler, getattr(state, "resolve_browser_session", None))
        request._portal_http_handler = handler
    return handler


def _run_sync_handler(request: Request, body, stream) -> None:
    handler = _http_request(request)
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"{handler.command} {handler.path} HTTP/1.1"
    handler.close_connection = True
    handler.directory = str(portal.ROOT)
    handler.rfile = body
    handler.wfile = stream
    server_host, server_port = request.scope.get("server") or ("127.0.0.1", 0)
    handler.server = SimpleNamespace(server_address=(server_host, int(server_port or 0)))
    method = getattr(handler, f"do_{handler.command}", None)
    if method is None:
        if http_responses._is_json_api_path(handler.path):
            http_responses._serve_http_error(handler, 405, "Method Not Allowed")
        else:
            handler.send_error(405, "Method Not Allowed")
    else:
        method()


async def portal_http(request: Request) -> Response:
    body = tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY_BYTES)
    stream = _ResponseStream(asyncio.get_running_loop())
    work = None
    timings = {}

    def execute():
        started = time.perf_counter()
        timings["portal_queue"] = (started - submitted) * 1000
        error = None
        try:
            with capture_timings(timings):
                _run_sync_handler(request, body, stream)
        except BaseException as exc:
            error = exc
        finally:
            body.close()
            timings["portal_handler"] = (time.perf_counter() - started) * 1000
            stream.finish(error)

    def timing_header():
        # Handler wall time is final only if it already ended. For an open
        # stream, report just queue/domain timings known when headers arrive.
        return ", ".join(f"{name};dur={duration:.3f}" for name, duration in tuple(timings.items()))

    try:
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_REQUEST_BODY_BYTES:
                return _json_error(413, f"request body exceeds {MAX_REQUEST_BODY_BYTES // (1024 * 1024)} MiB")
            body.write(chunk)
        body.seek(0)
        state = getattr(request.scope.get("app"), "state", None)
        executor = getattr(state, "http_handler_executor", None)
        if request.method in {"GET", "HEAD"} and request.url.path.startswith("/static/"):
            executor = getattr(state, "static_handler_executor", None) or executor
        submitted = time.perf_counter()
        work = asyncio.get_running_loop().run_in_executor(executor, execute)
        try:
            await asyncio.shield(stream.ready)
        except asyncio.CancelledError:
            stream.closed.set()
            # The worker retains the request body until it finishes. Observe
            # a possible later header failure without resending the operation.
            stream.ready.add_done_callback(lambda ready: ready.exception())
            raise
    except Exception as exc:
        stream.closed.set()
        if http_responses._is_json_api_path(request.url.path):
            status, payload = exception_http_error(exc)
            response = JSONResponse(payload, status_code=status)
            if timings:
                response.headers.append("server-timing", timing_header())
            return response
        raise
    finally:
        if work is None:
            body.close()
    response = _BridgeResponse(stream)
    response.headers.append("server-timing", timing_header())
    return response


def _query_set(request: Request, key: str) -> set[str]:
    return {item.strip() for value in request.query_params.getlist(key)
            for item in value.split(",") if item.strip()}


def _sse(event: str, payload: dict, *, event_id: str = "") -> bytes:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    identity = f"id: {event_id}\n" if event_id else ""
    return f"{identity}event: {event}\ndata: {encoded}\n\n".encode("utf-8")


async def _gzip_events(events: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    # Each event must be decodable immediately. Reset the dictionary at
    # event boundaries so later messages cannot reference earlier content.
    encoder = zlib.compressobj(level=3, wbits=16 + zlib.MAX_WBITS)

    def frame(data: bytes) -> bytes:
        return encoder.compress(data) + encoder.flush(zlib.Z_FULL_FLUSH)

    async with aclosing(events):
        async for data in events:
            yield frame(data) if len(data) < 65536 else await asyncio.to_thread(frame, data)
    yield encoder.flush()


def _event_response(request: Request, events: AsyncIterator[bytes]) -> StreamingResponse:
    headers = {"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no", "Vary": "Accept-Encoding"}
    if http_responses._accepts_gzip(request):
        events = _gzip_events(events)
        headers["Content-Encoding"] = "gzip"
    return StreamingResponse(events, media_type="text/event-stream", headers=headers)


async def portal_events(request: Request):
    handler = _http_request(request)
    try:
        actor = await asyncio.to_thread(http_auth._get_page_api_actor, handler)
        browser_session = bool(actor) and http_auth._get_session_username(handler) == actor
    except PermissionError as exc:
        return _json_error(403, str(exc))
    except Exception as exc:
        LOGGER.warning("Page event stream identity verification failed: %s; frames=%s",
                       type(exc).__name__, failure_frames(exc))
        return _json_error(503, "Page identity verification unavailable")
    if not actor:
        if request.headers.get("Authorization"):
            return _json_error(401, "Authentication required")
        return RedirectResponse("/login", status_code=302)
    repo_ids = {rid for rid in _query_set(request, "repo_ids") if re.fullmatch(r"repo_[0-9a-f]{12}", rid)}
    subscription_filter = ChangeSubscription(_query_set(request, "domains"), _query_set(request, "resident_ids"))
    ensure_notification_listener()
    fanout = getattr(request.app.state, "notification_fanout", None)
    payload_executor = getattr(request.app.state, "sse_payload_executor", None)
    realtime_lifecycle = getattr(
        request.app.state, "realtime_lifecycle", None
    )
    if (
        not isinstance(realtime_lifecycle, RealtimeConnectionLifecycle)
        or not realtime_lifecycle.accepting
        or not isinstance(fanout, AsyncNotificationFanout)
        or payload_executor is None
    ):
        return _json_error(503, "Portal realtime notifications are unavailable")

    async def events() -> AsyncIterator[bytes]:
        if not realtime_lifecycle.accepting:
            return
        subscription = fanout.subscribe(subscription_filter.accepts)
        drain_wait = asyncio.create_task(realtime_lifecycle.drain_event.wait())
        try:
            yield b"retry: 1500\n\n"
            # A page that reconnects to a newly started Web reloads to get the new assets.
            yield _sse("portal-ready", {"snapshot_required": True, "server_started_at": http_instance._SERVER_STARTED_AT})
            renew_after = 0.0
            while True:
                if repo_ids and time.monotonic() >= renew_after:
                    try:
                        await asyncio.to_thread(renew_open_repos, actor, repo_ids)
                    except Exception:
                        LOGGER.exception("Could not renew repo file watches")
                    renew_after = time.monotonic() + 30
                batch = await subscription.wait(SSE_HEARTBEAT_SECONDS)
                if batch is None:
                    yield _sse("heartbeat", {"at": time.time()})
                    continue
                if batch.closed:
                    return
                if batch.snapshot_required:
                    yield _sse(
                        "portal-change",
                        {
                            "domains": [],
                            "changed": {},
                            "snapshot_required": True,
                        },
                    )
                    continue
                loop = asyncio.get_running_loop()
                payload_future = loop.run_in_executor(
                    payload_executor,
                    partial(
                        web_read_caches._portal_change_payload,
                        actor,
                        list(batch.notifications),
                        subscription_filter.domains,
                        browser_session,
                    ),
                )
                try:
                    done, _pending = await asyncio.wait(
                        {payload_future, drain_wait},
                        timeout=SSE_PAYLOAD_TIMEOUT_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if drain_wait in done or realtime_lifecycle.drain_event.is_set():
                        payload_future.cancel()
                        return
                    if payload_future not in done:
                        payload_future.cancel()
                        yield _sse(
                            "portal-change",
                            {
                                "domains": [],
                                "changed": {},
                                "snapshot_required": True,
                            },
                        )
                        continue
                except asyncio.CancelledError:
                    payload_future.cancel()
                    raise
                payload = await payload_future
                if (
                    realtime_lifecycle.drain_event.is_set()
                    or not realtime_lifecycle.accepting
                ):
                    return
                if payload["domains"] or payload["snapshot_required"]:
                    yield _sse("portal-change", payload)
        finally:
            drain_wait.cancel()
            with suppress(asyncio.CancelledError):
                await drain_wait
            subscription.close()

    return _event_response(request, events())


def _instruction_principal(request: Request) -> tuple[str, str]:
    """(caller, entry) of an ``/api/instructions/execute`` request.

    Pages authenticate with the login session; the command-line client with
    the bearer token Portal issued to the Resident.
    """

    handler = _http_request(request)
    identity = http_auth._get_agent_api_auth(handler, scope="instructions")
    if identity is None:
        return "", ""
    handler.resource_lifecycle_id = identity.get("resource_lifecycle_id", "")
    if identity.get("instruction_scope") == "script":
        handler.instruction_scope = "script"
    return str(identity["id"]), "web" if identity["type"] == "human" else "cli"



def _execution_id(request: Request, entry: str) -> str:
    """The Resident execution a command-line call runs in, so the resource
    content it changes is recorded with that execution."""

    from management_portal.runtime.runtime_identity_headers import runtime_identity_header
    return runtime_identity_header(request.headers, "X-Portal-Execution-ID") if entry == "cli" else ""


def _same_origin(request: Request) -> bool:
    return bool(http_auth._same_origin_request(_http_request(request)))


def _authenticated_api(message: str, *, same_origin: bool, **fields):
    """Bind the instruction principal before reading a body or starting domain work."""
    def decorate(endpoint):
        @wraps(endpoint)
        async def authenticated(request: Request):
            caller, entry = await asyncio.to_thread(_instruction_principal, request)
            if not caller:
                return _json_error(401, message, **fields)
            if same_origin and entry == "web" and not _same_origin(request):
                return _json_error(403, "跨站请求被拒绝")
            return await endpoint(request, caller, entry)
        return authenticated
    return decorate


@_authenticated_api("需要登录或有效凭证", same_origin=True)
async def tool_settings_api(request: Request, caller: str, entry: str):
    from ..execution.shared import tool_settings
    from ..hatg.contracts import InstructionContext, ERROR_STATUS, normalize_error
    context = InstructionContext(caller, entry, execution_id=_execution_id(request, entry))
    try:
        if request.method == 'GET':
            value = await asyncio.to_thread(tool_settings.view, context, request.query_params.get('resident_id'))
        else:
            payload = await request.json()
            value = await asyncio.to_thread(tool_settings.save, context, payload)
        return JSONResponse(value)
    except Exception as exc:
        error = normalize_error(exc)
        fields = error.to_dict()
        return _json_error(ERROR_STATUS.get(error.code, 400), fields.pop('message'), **fields)


@_authenticated_api("需要登录或有效凭证", same_origin=True)
async def tools_api(request: Request, caller: str, entry: str):
    from ..resources.tool_gateway import execute, list_tools
    from ..hatg.contracts import ERROR_STATUS, InstructionContext, InstructionError
    if request.method == "GET":
        return JSONResponse(await asyncio.to_thread(list_tools, caller))
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        from ..hatg.kernel import new_instruction_id
        error = InstructionError("instruction.invalid_arguments", "Invalid JSON in tool call")
        return JSONResponse({
            "call_id": new_instruction_id("web"),
            "status": "failed",
            "replayed": False,
            "error": error.to_dict(),
        }, status_code=ERROR_STATUS[error.code])
    context = InstructionContext(caller, entry, execution_id=_execution_id(request, entry),
        resource_lifecycle_id=(getattr(_http_request(request), "resource_lifecycle_id", "")
                               or request.headers.get("X-Portal-Resource-Lifecycle", "")))
    result = await asyncio.to_thread(execute, payload, context)
    status = 200 if result["status"] == "committed" else ERROR_STATUS.get(result["error"]["code"], 400)
    return JSONResponse(result, status_code=status)


def _instruction_response(request: Request, result, status: int) -> Response:
    if status == 404:
        # All instructions share the same HTTP path. Identify the operation
        # without recording request arguments or private error details.
        logging.getLogger("uvicorn.error").info(
            "HATG HTTP 404 instruction=%s instruction_id=%s", result.instruction, result.instruction_id,
        )
    response = JSONResponse(result.to_payload(), status_code=status)
    if status != 200:
        return response
    response.headers["Vary"] = "Accept-Encoding"
    encoded, encoding = http_responses._encode_response_payload(request, response.body, response.media_type)
    if encoding and len(encoded) < len(response.body):
        return Response(encoded, media_type=response.media_type, headers={
            "Content-Encoding": encoding, "Vary": "Accept-Encoding",
        })
    return response


@_authenticated_api("需要登录，或使用有效的 User / Resident 凭证", same_origin=True, details={"guide": "/guide/agent.md"})
async def instruction_execute(request: Request, caller: str, entry: str):
    """The one instruction address (decision_898b8911a2ff “调用入口”)."""

    from ..hatg import routing
    from ..hatg.contracts import ERROR_STATUS, InstructionCall, InstructionContext, InstructionError, failed_result
    from ..hatg.kernel import new_instruction_id

    payload = None
    try:
        payload = await request.json()
        call = InstructionCall.from_payload(payload)
        from management_common.principal.principal_core import actor_principal
        execution_id = _execution_id(request, entry) if actor_principal(caller).kind == "resident" else ""
        scope = getattr(_http_request(request), "instruction_scope", "instruction")
        declaration = routing.declaration_for(call.instruction, scope=scope)
        admission = None
        if declaration.page_access:
            admission = await asyncio.to_thread(http_auth.verify_page_admission, _http_request(request),
                                                caller, entry, call, declaration.page_access)
        context = InstructionContext(
            caller=caller, entry=entry, execution_id=execution_id,
            resource_lifecycle_id=(getattr(_http_request(request), "resource_lifecycle_id", "")
                               or request.headers.get("X-Portal-Resource-Lifecycle", "")),
        )
    except InstructionError as exc:
        name = str(payload.get("instruction") or "") if isinstance(payload, dict) else ""
        return _instruction_response(request, failed_result(new_instruction_id("entry"), name, exc),
                                     ERROR_STATUS.get(exc.code, 400))
    except Exception as exc:  # noqa: BLE001 - malformed JSON or call
        name = str(payload.get("instruction") or "") if isinstance(payload, dict) else ""
        error = InstructionError("instruction.invalid_arguments", str(exc) or "调用格式无效")
        return JSONResponse(failed_result(new_instruction_id("entry"), name, error).to_payload(), status_code=400)
    if not declaration.streaming:
        executor = getattr(request.app.state, "instruction_executor", None)
        loop = asyncio.get_running_loop()

        def execute(may_reconnect):
            from management_portal.hatg.page_admission import bind
            with bind(admission):
                result = routing.execute(call, context, scope=scope)
            if may_reconnect and result.status == "failed":
                error = result.error or {}
                details = error.get("details") or {}
                reason = details.get("reason")
                if (error.get("code") == "instruction.owner_unavailable" and error.get("retryable")
                        and (reason in ("lineage.unavailable", "resource.unavailable", "rpc.unavailable")
                             or (not reason and details.get("owner")))):
                    return None
            # Serialize and compress large replies off the ASGI event loop.
            status = 200 if result.status == "committed" else ERROR_STATUS.get(str((result.error or {}).get("code")), 500)
            return _instruction_response(request, result, status)

        try:
            # Wait out a short socket restart without holding a read checkout
            # or executor thread. Never replay writes or retry busy responses.
            if not declaration.mutates:
                from management_common.service.socket import retry_delays
                for delay in islice(retry_delays(), 5):
                    response = await loop.run_in_executor(executor, execute, True)
                    if response is not None:
                        return response
                    await asyncio.sleep(delay)
            return await loop.run_in_executor(executor, execute, False)
        except asyncio.CancelledError:
            # Stopping the HTTP wait cannot cancel the owner's instruction (or
            # even its executor thread).  A shutdown must not turn that unknown
            # outcome into a plain-text 500 or an assertion of rollback.
            error = InstructionError(
                "instruction.owner_unavailable",
                "指令回执等待已中断，提交结果尚未确认。请核对原调用结果。",
                commit_state="unknown",
                retryable=not declaration.mutates or bool(call.idempotency_key),
                details={"reason": "web_request_interrupted"},
            )
            return JSONResponse(
                failed_result(new_instruction_id("entry"), call.instruction, error).to_payload(),
                status_code=503,
            )

    async def events() -> AsyncIterator[bytes]:
        from ..hatg.socket_rpc import StreamCancellation

        queue: asyncio.Queue = asyncio.Queue(maxsize=16)
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        cancellation = StreamCancellation()

        def publish(item) -> bool:
            if stop.is_set():
                return False
            pending = asyncio.run_coroutine_threadsafe(queue.put(item), loop)
            while not stop.is_set():
                try:
                    pending.result(timeout=0.1)
                    return True
                except FutureTimeoutError:
                    continue
            pending.cancel()
            return False

        def pump() -> None:
            try:
                from management_portal.hatg.page_admission import bind
                with bind(admission):
                    for batch in routing.stream(call, context, cancellation=cancellation):
                        if not publish(("batch", batch)):
                            return
                publish(("end", None))
            except Exception as exc:  # noqa: BLE001
                if not stop.is_set():
                    from ..hatg.contracts import normalize_error

                    publish(("error", normalize_error(exc).to_dict()))

        worker = loop.run_in_executor(getattr(request.app.state, "sse_payload_executor", None), pump)
        try:
            yield b"retry: 3000\n\n"
            while True:
                try:
                    kind, value = await asyncio.wait_for(queue.get(), timeout=SSE_HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield _sse("heartbeat", {"at": time.time()})
                    continue
                if kind == "batch":
                    cursor = value[-1].get("cursor") if value and isinstance(value[-1], dict) else None
                    yield _sse("batch", {"items": value}, event_id=str(cursor or ""))
                elif kind == "error":
                    from .localization import localize_error, request_locale

                    yield _sse("error", localize_error(value, request_locale(request.headers)))
                    return
                else:
                    yield _sse("end", {})
                    return
        finally:
            stop.set()
            cancellation.cancel()
            worker.cancel()

    return _event_response(request, events())


@_authenticated_api("需要登录", same_origin=True)
async def upload_bytes(request: Request, caller: str, _entry: str):
    """Data channel of ``CreateUpload``: the creator writes the declared bytes once."""

    from ..resources.isa import MAX_UPLOAD_BYTES, complete_upload

    declared = str(request.headers.get("content-length") or "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        return _json_error(413, "上传超过大小上限")  # refused before reading the body
    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            return _json_error(413, "上传超过大小上限")
        chunks.append(chunk)
    try:
        result = await asyncio.to_thread(
            complete_upload, request.path_params["upload_id"], b"".join(chunks), actor=caller,
        )
    except Exception as exc:  # noqa: BLE001
        status, payload = exception_http_error(exc)
        return JSONResponse(payload, status_code=status)
    return JSONResponse(result)


@_authenticated_api("需要登录", same_origin=True)
async def upload_delete(request: Request, caller: str, _entry: str):
    """The browser's file-removal endpoint; not a HATG instruction."""
    from ..resources.upload_files import remove_upload

    try:
        result = await asyncio.to_thread(remove_upload, request.path_params["upload_id"])
    except Exception as exc:  # noqa: BLE001
        status, payload = exception_http_error(exc)
        return JSONResponse(payload, status_code=status)
    return JSONResponse(result)


@_authenticated_api("需要登录", same_origin=False)
async def upload_content(request: Request, caller: str, _entry: str):
    """The upload URL reads the same file as ResourceService and shared preview."""

    from ..resources import get_resource_service
    from ..resources.content_payload import resolved_media_type
    from .http_files import authorized_resource_response
    from ..resources.office_preview import OfficePreviewError, OfficePreviewTimeout, resource_pdf

    service = get_resource_service()
    address = {"upload_id": request.path_params["upload_id"]}
    download = request.query_params.get("download") == "1"
    try:
        if request.query_params.get("preview") == "pdf" and not download:
            converted = await asyncio.to_thread(resource_pdf, service, address, actor=caller)
            return FileResponse(converted, media_type="application/pdf",
                                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                         "Content-Security-Policy": "sandbox"})
        resolved = await asyncio.to_thread(service.resolve, address, actor=caller)
        response, headers, chunks = await asyncio.to_thread(
            authorized_resource_response,
            _http_request(request),
            resource_service=service, address=address, actor=caller, resolved=resolved,
            content_type=resolved_media_type(resolved, fallback="application/octet-stream"), download=download,
        )
    except OfficePreviewTimeout as exc:
        return _json_error(exc.http_status, str(exc))
    except OfficePreviewError as exc:
        return _json_error(422, str(exc))
    except Exception as exc:  # noqa: BLE001
        status, payload = exception_http_error(exc)
        return JSONResponse(payload, status_code=status)
    return StreamingResponse(chunks, status_code=response.status, headers=headers)


@_authenticated_api("需要登录，或使用 Portal 发给 Resident 的凭证", same_origin=False)
async def resource_download(request: Request, caller: str, _entry: str):
    """Download address of an oversized ``ReadResource`` result: its caller only, until it expires.

    A single ``Range: bytes=a-b`` is served as a segment; every read passes the
    resource's permission check again.
    """

    from ..resources.isa import read_download
    from ..resources import get_resource_service
    from .http_files import authorized_resource_response

    try:
        record = await asyncio.to_thread(read_download, request.path_params["token"], caller)
        service = get_resource_service()
        resolved = await asyncio.to_thread(service.resolve, record["address"], actor=caller)
        response, headers, chunks = await asyncio.to_thread(
            authorized_resource_response,
            _http_request(request),
            resource_service=service, address=record["address"], actor=caller, resolved=resolved,
            content_type=str(record.get("content_type") or "application/octet-stream"), download=True,
        )
    except Exception as exc:  # noqa: BLE001
        status, payload = exception_http_error(exc)
        return JSONResponse(payload, status_code=status)
    headers["Cache-Control"] = "private, no-store"
    return StreamingResponse(chunks, status_code=response.status, headers=headers)


def end_realtime_streams(state) -> None:
    """Refuse new event streams and end the open ones: the Web process is stopping."""
    realtime_lifecycle = getattr(state, "realtime_lifecycle", None)
    if isinstance(realtime_lifecycle, RealtimeConnectionLifecycle):
        realtime_lifecycle.begin_drain()
    fanout = getattr(state, "notification_fanout", None)
    if isinstance(fanout, AsyncNotificationFanout):
        fanout.close()


def memory_diagnostics() -> dict:
    state = app.state
    fanout = getattr(state, 'notification_fanout', None)
    executors = {}
    for name in ('http_handler_executor', 'instruction_executor', 'static_handler_executor', 'sse_payload_executor'):
        executor = getattr(state, name, None)
        if executor is not None:
            executors[name] = {'threads': len(executor._threads), 'queued': executor._work_queue.qsize(),
                               'capacity': executor._max_workers}
    return {'notifications': get_notification_hub().memory_diagnostics(),
            'fanout': fanout.memory_diagnostics() if fanout is not None else {}, 'executors': executors}


@asynccontextmanager
async def lifespan(_app: Starlette):
    from . import frontend_publication
    frontend_publication.start()
    # Features run their background work while Web runs (``web.lifespan``).
    feature_stops = [stop for _feature, start in contributions("web.lifespan") if (stop := start())]
    notification_fanout = AsyncNotificationFanout(
        get_notification_hub(),
        subscriber_queue_size=SSE_SUBSCRIBER_QUEUE_SIZE,
    )
    from ..notifications.task_changes import start_task_listener
    feature_stops.append(start_task_listener())
    from .home_changes import start_home_listener
    feature_stops.append(start_home_listener())
    notification_fanout.start()
    ensure_notification_listener()

    unsubscribe_sidebar_cache = get_notification_hub().subscribe(web_read_caches.invalidate_sidebar_projection)
    http_handler_executor = ThreadPoolExecutor(
        max_workers=http_handler_workers(),
        thread_name_prefix="portal-http",
    )
    instruction_executor = ThreadPoolExecutor(
        max_workers=INSTRUCTION_HANDLER_WORKERS,
        thread_name_prefix="portal-instruction",
    )
    static_handler_executor = ThreadPoolExecutor(
        max_workers=STATIC_HANDLER_WORKERS,
        thread_name_prefix="portal-static",
    )
    sse_payload_executor = ThreadPoolExecutor(
        max_workers=SSE_PAYLOAD_WORKERS,
        thread_name_prefix="portal-sse-payload",
    )
    _app.state.notification_fanout = notification_fanout
    _app.state.http_handler_executor = http_handler_executor
    _app.state.static_handler_executor = static_handler_executor
    _app.state.instruction_executor = instruction_executor
    _app.state.sse_payload_executor = sse_payload_executor
    _app.state.realtime_lifecycle = RealtimeConnectionLifecycle()
    from .web_instruction_server import start_web_instruction_server

    instruction_server = await asyncio.to_thread(start_web_instruction_server)
    try:
        stop_tasks = business_tasks_runtime.service_lifespan("Web", contributions("business_tasks.handlers.Web"))
        try:
            yield
        finally:
            if stop_tasks is not None:
                await asyncio.to_thread(stop_tasks)
    finally:
        end_realtime_streams(_app.state)
        if instruction_server is not None:
            await asyncio.to_thread(instruction_server.stop)
        unsubscribe_sidebar_cache()
        resident_sidebar_backend.invalidate_snapshot_cache()
        for stop in reversed(feature_stops):
            await asyncio.to_thread(stop)
        http_handler_executor.shutdown(wait=False, cancel_futures=True)
        static_handler_executor.shutdown(wait=False, cancel_futures=True)
        instruction_executor.shutdown(wait=False, cancel_futures=True)
        sse_payload_executor.shutdown(wait=False, cancel_futures=True)
        await asyncio.to_thread(close_notifications)


async def _route_http_error(request: Request, exc: HTTPException):
    if exc.status_code in {204, 304}:
        return Response(status_code=exc.status_code, headers=exc.headers)
    if http_responses._is_json_api_path(request.url.path):
        response = _json_error(exc.status_code, str(exc.detail))
        if exc.headers:
            response.headers.update(exc.headers)
        return response
    return PlainTextResponse(exc.detail, status_code=exc.status_code, headers=exc.headers)


def _independent_api_error_boundary(
    endpoint: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    @wraps(endpoint)
    async def guarded(request: Request) -> Response:
        try:
            response = await endpoint(request)
        except HTTPException:
            raise
        except Exception as exc:
            status, payload = exception_http_error(exc)
            response = JSONResponse(payload, status_code=status)
        # Instruction results and API errors are current facts and are never
        # cached; an endpoint that chose its own policy (upload content,
        # downloads, event streams) keeps it (decision_f25266e5a0e7 “HTTP 缓存”).
        response.headers.setdefault("cache-control", "no-store")
        return response

    return guarded


app = Starlette(
    lifespan=lifespan,
    exception_handlers={HTTPException: _route_http_error},
    routes=[
        Route("/api/events", _independent_api_error_boundary(portal_events), methods=["GET"]),
        Route("/api/tool-settings", _independent_api_error_boundary(tool_settings_api), methods=["GET", "PUT"]),
        Route("/api/tools", _independent_api_error_boundary(tools_api), methods=["GET"]),
        Route("/api/tools/execute", _independent_api_error_boundary(tools_api), methods=["POST"]),
        Route("/api/instructions/execute", _independent_api_error_boundary(instruction_execute), methods=["POST"]),
        Route("/api/uploads/{upload_id}", _independent_api_error_boundary(upload_bytes), methods=["PUT", "POST"]),
        Route("/api/uploads/{upload_id}", _independent_api_error_boundary(upload_content), methods=["GET"]),
        Route("/api/uploads/{upload_id}", _independent_api_error_boundary(upload_delete), methods=["DELETE"]),
        Route("/api/resources/download/{token}", _independent_api_error_boundary(resource_download), methods=["GET"]),
        Route(
            "/{path:path}",
            portal_http,
            methods=["GET", "HEAD", "POST", "OPTIONS"],
        ),
    ]
)


from .localization import PortalLocaleMiddleware
app.add_middleware(PortalLocaleMiddleware)
