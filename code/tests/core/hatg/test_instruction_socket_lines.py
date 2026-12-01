"""Local instruction socket response contract across owners.

:module: lineage.hatg
:importance: P1
"""
from collections import UserDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import socket
from threading import Event
from types import SimpleNamespace

import pytest

from management_common.rpc_auth import sign_rpc_auth
from management_portal.execution.service import _ExecutionRequestHandler
from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionResult
from management_portal.hatg.socket_rpc import METHOD
from management_portal.resources.server import ResourceServiceServer, _ResourceRequestHandler
from management_portal.society_service.server import (
    LineageReadProcessPool, SocietyServiceServer, _LineageRequestHandler,
)
from management_portal.web.web_instruction_server import _Handler
from tests.support.rpc_test_support import socket_rpc_authenticator

HANDLERS = {
    "execution": _ExecutionRequestHandler,
    "resource": _ResourceRequestHandler,
    "lineage": _LineageRequestHandler,
    "web": _Handler,
}
BATCH = '{"id":"r","ok":true,"batch":[{"text":"目录🌍\\n"}]}\n'.encode()
END = b'{"id":"r","ok":true,"end":true}\n'
DENIED = (
    '{"id":"r","ok":false,"error":{"code":"instruction.forbidden","message":"调用者断言与签名不一致",'
    '"retryable":false,"commit_state":"not_committed","details":{}}}\n'
).encode()


@contextmanager
def receive(owner, verifier, instruction, *, caller="alice", pool=None, disconnect_before_dispatch=False):
    params = {"context": {"entry": "web", "caller": caller}, "call": {"instruction": instruction}}
    auth = sign_rpc_auth(verifier.key, METHOD, params, actor="alice")
    envelope = {"id": "r", "method": METHOD, "auth": auth, "params": params}
    if owner == "lineage":
        server = object.__new__(SocietyServiceServer)
        server.read_pool = pool or SimpleNamespace(workers=0)
        server._finish_changes = lambda changes: None
    elif owner == "resource":
        server = object.__new__(ResourceServiceServer)
        server._rpc_signing_key = verifier.key
    else:
        server = SimpleNamespace()
    server.rpc_auth = verifier

    client, connection = socket.socketpair()
    client.settimeout(5)

    def handle():
        with connection:
            HANDLERS[owner](connection, None, server)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with client:
            client.sendall(json.dumps(envelope).encode() + b"\n")
            if disconnect_before_dispatch:
                client.shutdown(socket.SHUT_RDWR)
            task = executor.submit(handle)
            yield client
        task.result(timeout=5)


@pytest.fixture
def verifier(tmp_path, socket_rpc_authenticator):
    return socket_rpc_authenticator(tmp_path / "service.sock")


@pytest.mark.parametrize("owner", HANDLERS)
def test_response_and_caller_error_bytes(owner, verifier, monkeypatch):
    """四个接收入口逐字节返回 UTF-8 结果，签名主体和上下文不一致时拒绝调度。"""
    calls = []

    def execute(call, context, **kwargs):
        calls.append((context.caller, kwargs["owner"]))
        return InstructionResult("i", call.instruction, "committed", result={"text": "目录🌍\n"})

    monkeypatch.setattr(routing, "execute_local", execute)
    with receive(owner, verifier, "GetLineage") as client, client.makefile("rb") as stream:
        assert stream.read() == (
            '{"id":"r","ok":true,"result":{"schema":"tfi.hatg-instruction-result.v2",'
            '"instruction_id":"i","instruction":"GetLineage","status":"committed","replayed":false,'
            '"result":{"text":"目录🌍\\n"}}}\n'
        ).encode()
    with receive(owner, verifier, "GetLineage", caller="bob") as client, client.makefile("rb") as stream:
        assert stream.read() == DENIED
    assert calls == [("alice", owner)]


@pytest.mark.parametrize("owner", HANDLERS)
@pytest.mark.parametrize("outcome", ["end", "error", "disconnect"])
def test_stream_flush_and_exit(owner, verifier, monkeypatch, outcome):
    """首批即时可读，后续批、终止、异常和对端断开均释放订阅及请求线程。"""
    resume, released = Event(), Event()
    advanced = []

    def batches(call, context, **kwargs):
        assert (context.caller, kwargs["owner"]) == ("alice", owner)
        try:
            yield [{"text": "目录🌍\n"}]
            assert resume.wait(5)
            if outcome == "error":
                raise ValueError("订阅失败")
            yield []
            advanced.append(True)
        finally:
            released.set()

    monkeypatch.setattr(routing, "stream_local", batches)
    if outcome != "disconnect":
        monkeypatch.setattr(HANDLERS[owner], "wbufsize", 8192)
    with receive(owner, verifier, "WatchLineage") as client, client.makefile("rb") as stream:
        try:
            assert stream.readline() == BATCH
            if outcome == "disconnect":
                client.shutdown(socket.SHUT_RDWR)
        finally:
            resume.set()
        if outcome == "end":
            assert stream.read() == b'{"id":"r","ok":true,"batch":[]}\n' + END
        elif outcome == "error":
            assert stream.read() == (
                '{"id":"r","ok":false,"error":{"code":"instruction.invalid_arguments","message":"订阅失败",'
                '"retryable":false,"commit_state":"not_committed","details":{}}}\n'
            ).encode()
    assert released.is_set()
    assert bool(advanced) == (outcome == "end")


@pytest.mark.parametrize("owner", HANDLERS)
def test_owner_domain_values(owner, verifier, monkeypatch):
    """Society 递归转换路径、映射键和容器；其余入口保留 JSON 无法编码时的错误。"""
    payload = UserDict({7: (Path("目录"), [frozenset({"单项"}), {4}]), "空": None})
    monkeypatch.setattr(routing, "stream_local", lambda *args, **kwargs: iter([[payload]]))
    with receive(owner, verifier, "WatchLineage") as client, client.makefile("rb") as stream:
        if owner == "lineage":
            assert stream.read() == (
                '{"id":"r","ok":true,"batch":[{"7":["目录",[["单项"],[4]]],"空":null}]}\n'.encode() + END
            )
        else:
            failure = json.loads(stream.read())
            assert failure["ok"] is False
            assert failure["error"]["message"] == "Object of type UserDict is not JSON serializable"


def test_disconnected_pooled_read_reuses_worker(verifier):
    """读请求断开后同一个 Society 子进程仍可接收下一次读请求并复核调用者。"""
    pool = LineageReadProcessPool(1)
    try:
        pids = pool.health()["worker_pids"]
        assert len(pids) == 1
        with receive("lineage", verifier, "GetLineage", caller="bob", pool=pool, disconnect_before_dispatch=True):
            pass
        with receive("lineage", verifier, "GetLineage", caller="bob", pool=pool) as client, client.makefile("rb") as stream:
            assert stream.read() == DENIED
        assert pool.health()["worker_pids"] == pids
    finally:
        pool.close()
