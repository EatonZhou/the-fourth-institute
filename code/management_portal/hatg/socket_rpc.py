"""The ``instruction.execute`` Unix socket method (decision_96a887d83e8a).

Every owning service answers ``instruction.execute`` on its own socket.  A
request carries one complete call, the entry kind and the caller identity the
entry has already established.  A non-streaming call gets one response line;
a streaming call gets one line per batch and a final ``end`` line, and the
subscription stops when the caller closes the connection.
"""
from __future__ import annotations
from management_common.runtime_configuration import configuration

import json
import secrets
import socket
import threading
import time
import math
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator

from management_common.service.socket import connect_service

from .contracts import InstructionCall, InstructionContext, InstructionError, InstructionResult, failed_result


METHOD = "instruction.execute"
DEFAULT_TIMEOUT_SECONDS = 2700.0
STREAM_IDLE_TIMEOUT_SECONDS = 360.0


def write_response_line(stream: BinaryIO, payload: dict[str, Any]) -> None:
    """Make one compact UTF-8 response visible before the next batch is ready."""
    stream.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    stream.flush()


class StreamCancellation:
    """Interrupt a remote stream's blocking read when its consumer disconnects."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._connection: socket.socket | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def bind(self, connection: socket.socket) -> None:
        with self._lock:
            self._connection = connection
            cancelled = self._cancelled
        if cancelled:
            self._shutdown(connection)

    def release(self, connection: socket.socket) -> None:
        with self._lock:
            if self._connection is connection:
                self._connection = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            connection = self._connection
        if connection is not None:
            self._shutdown(connection)

    @staticmethod
    def _shutdown(connection: socket.socket) -> None:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def web_service_socket() -> Path:
    """The Web deployment's instruction socket; its RPC signing key lies beside it.

    A Web process serves its own deployment. The shared services have none and
    use the Web whose code they run: Dev when the instance has one.
    """
    return owner_socket("web")


_SERVICE_BY_OWNER = {"lineage": "society", "resource": "resource", "execution": "execution", "web": "web"}


def owner_socket(owner: str) -> Path:
    service = _SERVICE_BY_OWNER.get(owner)
    if service is None:
        raise ValueError(f"unknown instruction owner: {owner}")
    return configuration().service_socket(service)


def request_params(call: InstructionCall, context: InstructionContext) -> dict[str, Any]:
    """The call and its entry context; the owner checks the caller's own permissions."""

    from .page_admission import current

    params = {"call": call.to_payload(), **_context_params(context)}
    admission = current(call, context)
    if admission is not None:
        # A lookup hint for the receiver. Never send session authority or credentials.
        params["page_principal_lineage"] = admission.lineage_id
    return params


def _context_params(context: InstructionContext) -> dict[str, Any]:
    return {"context": context.to_payload()}


def _signed(owner: str, params: dict[str, Any], context: InstructionContext) -> dict[str, Any]:
    """Every owning service receives the authenticated entry's caller assertion."""
    from management_common.rpc_auth import request_auth

    return {"auth": request_auth(METHOD, params, socket_path=owner_socket(owner), actor=context.caller)}


def _open(owner: str, payload: dict[str, Any], timeout: float, context: InstructionContext, *, deadline: float | None = None, read_only: bool = False) -> tuple[socket.socket, Any]:
    connection: socket.socket | None = None
    sending = False
    try:
        # Only writes/streams without a caller deadline may wait for a restart.
        connection, _path = connect_service(owner_socket(owner), timeout=timeout, **({"restart_wait": 0} if deadline is not None or read_only else {}))
        payload = {**payload, **_signed(owner, payload["params"], context)}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Instruction deadline expired before send")
            connection.settimeout(remaining)
        sending = True
        connection.sendall(encoded)
        return connection, connection.makefile("rb")
    except OSError as exc:
        if connection is not None:
            connection.close()
            if not sending:
                # Signing failures are local authentication errors, not an
                # unavailable owner or an instruction eligible for replay.
                raise
        raise InstructionError(
            "instruction.owner_unavailable",
            f"拥有该指令的服务暂时不可用（{owner}）",
            details={"owner": owner},
            retryable=True,
            # sendall may have delivered the entire request before raising.
            commit_state="unknown" if sending else "not_committed",
        ) from exc
    except BaseException:
        if connection is not None:
            connection.close()
        raise


def _unavailable(owner: str, message: str) -> InstructionError:
    return InstructionError(
        "instruction.owner_unavailable",
        message,
        details={"owner": owner},
        retryable=True,
        commit_state="unknown",
    )


def _decode(owner: str, raw: bytes, request_id: str) -> dict[str, Any]:
    if not raw:
        raise _unavailable(owner, f"{owner} 关闭了连接，没有返回结果")
    try:
        response = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # EOF may split a UTF-8 character after the owner has committed.
        # Unreadable reply bytes say nothing about the instruction's arguments.
        raise _unavailable(owner, f"{owner} 返回了无法解析的结果") from exc
    if not isinstance(response, dict) or response.get("id") != request_id:
        raise _unavailable(owner, f"{owner} 返回了不匹配的响应")
    if not response.get("ok"):
        error = response.get("error") if isinstance(response.get("error"), dict) else {}
        raise InstructionError(
            str(error.get("code") or "instruction.failed"),
            str(error.get("message") or "指令执行失败"),
            details=error.get("details") if isinstance(error.get("details"), dict) else {},
            retryable=bool(error.get("retryable")),
            commit_state=str(error.get("commit_state") or "unknown"),
        )
    return response


def _forbid_blind_retry(call: InstructionCall, error: InstructionError) -> None:
    """A state change without an idempotency key may have run: do not invite a retry.

    The owner keeps executing after a lost connection or a timeout. Without a
    key a repeat would run it twice, so the caller must read the target first.
    """
    if error.code != "instruction.owner_unavailable" or error.commit_state != "unknown" or call.idempotency_key:
        return
    from .catalog import declaration

    try:
        mutates = declaration(call.instruction, scope="script").mutates
    except InstructionError:
        return
    if mutates:
        error.retryable = False
        error.details.setdefault("hint", "未带幂等键的变更指令结果未知；先读取目标对象核对结果，再决定是否重新提交")


def call_remote(
    owner: str, call: InstructionCall, context: InstructionContext, *, timeout: float | None = None,
    instruction_id: str = "", scope: str = "instruction",
) -> InstructionResult:
    from .catalog import declaration
    from .kernel import new_instruction_id

    spec = declaration(call.instruction, scope=scope)
    read_only = not spec.mutates and not spec.streaming
    deadline = None
    if timeout is not None:
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('transport timeout must be finite and positive')
        deadline = time.monotonic() + timeout
    budget = DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout
    # This ID is authenticated with the request and reserved by the owner.
    # A lost response still gives the caller an owner-routable lookup handle.
    instruction_id = instruction_id or new_instruction_id(owner)
    request_id = f"isa-{secrets.token_hex(10)}"
    params = request_params(call, context)
    params["instruction_id"] = instruction_id
    if scope != "instruction":
        params["scope"] = scope
    payload = {"id": request_id, "method": METHOD, "params": params}
    try:
        connection, stream = _open(owner, payload, budget, context, deadline=deadline, read_only=read_only)
        try:
            try:
                if deadline is None:
                    raw = stream.readline()
                else:
                    chunks = bytearray()
                    while b'\n' not in chunks:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('Instruction response deadline expired')
                        connection.settimeout(remaining)
                        part = connection.recv(65536)
                        if not part:
                            break
                        chunks.extend(part)
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Instruction response deadline expired')
                    raw = bytes(chunks).split(b'\n', 1)[0]
            except (OSError, TimeoutError) as exc:
                raise _unavailable(owner, f"等待 {owner} 返回结果超时或连接中断") from exc
            response = _decode(owner, raw, request_id)
        finally:
            stream.close()
            connection.close()
        result = response.get("result")
        if not isinstance(result, dict):
            raise _unavailable(owner, f"{owner} 返回的结果格式无效")
        return InstructionResult.from_payload(result)
    except InstructionError as exc:
        if read_only and exc.code == "instruction.owner_unavailable":
            exc.commit_state = "not_committed"
        else:
            _forbid_blind_retry(call, exc)
        return failed_result(instruction_id, call.instruction, exc)


def release_recovery_remote(owner: str, recovery_key: str, instruction_ids: list[str], context: InstructionContext) -> int:
    """Use the existing authenticated owner channel for a runtime acknowledgement."""
    request_id = f"isa-ack-{secrets.token_hex(10)}"
    params = _context_params(context)
    params["recovery_release"] = {"key": recovery_key, "instruction_ids": instruction_ids}
    payload = {"id": request_id, "method": METHOD, "params": params}
    # This is a short metadata acknowledgement, not an instruction that may
    # execute a long-running script. Failed acknowledgements remain queued.
    connection, stream = _open(owner, payload, 10.0, context)
    try:
        response = _decode(owner, stream.readline(), request_id)
        return int(response["result"]["released"])
    finally:
        stream.close()
        connection.close()


def stream_remote(
    owner: str, call: InstructionCall, context: InstructionContext, *, idle_timeout: float = STREAM_IDLE_TIMEOUT_SECONDS,
    cancellation: StreamCancellation | None = None,
) -> Iterator[list[dict[str, Any]]]:
    if cancellation is not None and cancellation.cancelled:
        return
    request_id = f"isa-{secrets.token_hex(10)}"
    params = request_params(call, context)
    payload = {"id": request_id, "method": METHOD, "params": params}
    connection, stream = _open(owner, payload, idle_timeout, context)
    if cancellation is not None:
        cancellation.bind(connection)
    try:
        while True:
            if cancellation is not None and cancellation.cancelled:
                return
            try:
                raw = stream.readline()
            except (OSError, TimeoutError) as exc:
                if cancellation is not None and cancellation.cancelled:
                    return
                raise _unavailable(owner, f"{owner} 的订阅连接中断") from exc
            if cancellation is not None and cancellation.cancelled:
                return
            response = _decode(owner, raw, request_id)
            if response.get("end"):
                return
            batch = response.get("batch")
            yield list(batch) if isinstance(batch, list) else []
    finally:
        if cancellation is not None:
            cancellation.release(connection)
        stream.close()
        connection.close()


def serve(
    params: Any,
    request_id: str,
    write_line: Callable[[dict[str, Any]], None],
    *,
    owner: str,
    verified_caller: str | None = None,
) -> None:
    """Answer one ``instruction.execute`` request on an owning service's socket."""

    from .routing import execute_local, stream_local

    def failure(exc: BaseException) -> dict[str, Any]:
        from .contracts import normalize_error

        error = normalize_error(exc)
        return {"id": request_id, "ok": False, "error": error.to_dict()}

    try:
        if not isinstance(params, dict):
            raise InstructionError("instruction.invalid_arguments", "params 必须是对象")
        context = InstructionContext.from_payload(params.get("context"))
        if verified_caller is None or verified_caller != context.caller:
            raise InstructionError("instruction.forbidden", "调用者断言与签名不一致")
        if "recovery_release" in params:
            ack = params["recovery_release"]
            if (not isinstance(ack, dict) or context.entry != "lineage" or not context.recovery_key
                    or ack.get("key") != context.recovery_key or "call" in params):
                raise InstructionError("instruction.forbidden", "恢复依赖释放缺少对应的运行身份")
            ids = ack.get("instruction_ids")
            if not isinstance(ids, list) or len(ids) > 4096 or not all(isinstance(i, str) for i in ids):
                raise InstructionError("instruction.invalid_arguments", "恢复依赖必须为有限的指令 ID 列表")
            from .routing import kernel_for
            released = kernel_for(owner, required=True).store.release_recovery(
                caller=context.caller, recovery_key=context.recovery_key, instruction_ids=ids,
            )
            write_line({"id": request_id, "ok": True, "result": {"released": released}})
            return
        call = InstructionCall.from_payload(params.get("call"))
        from .catalog import declaration

        scope = params.get("scope", "instruction")
        target = declaration(call.instruction, scope=scope)
        admission = None
        if target.page_access:
            if (owner != "resource" or target.owner_for(call.arguments) != owner or target.page_access != "principal"
                    or context.entry not in {"web", "cli"} or not isinstance(params.get("page_principal_lineage"), str)):
                raise InstructionError("instruction.forbidden", "此入口不能建立页面登录资格")
            from .page_admission import resource_principal
            admission = resource_principal(verified_caller, params["page_principal_lineage"], call, context)

    except Exception as exc:  # noqa: BLE001
        write_line(failure(exc))
        return
    if not target.streaming:
        from .page_admission import bind
        with bind(admission):
            result = execute_local(call, context, owner=owner, scope=scope, instruction_id=params.get("instruction_id", ""))
        write_line({"id": request_id, "ok": True, "result": result.to_payload()})
        return
    try:
        from .page_admission import bind
        with bind(admission):
            for batch in stream_local(call, context, owner=owner):
                write_line({"id": request_id, "ok": True, "batch": batch})
    except (BrokenPipeError, ConnectionResetError):
        return
    except Exception as exc:  # noqa: BLE001
        try:
            write_line(failure(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass
        return
    write_line({"id": request_id, "ok": True, "end": True})
