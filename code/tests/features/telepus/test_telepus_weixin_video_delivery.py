"""Isolated native Weixin video and lossless file recovery.

:module: platform.core
"""
import base64
import hashlib
import json
import socket
import struct
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from management_portal.features.telepus import outbound_tasks, weixin_http
from management_portal.features.telepus.portal_client import (
    ATTACHMENT_MAX_BYTES,
    PortalClient,
)
from management_portal.features.telepus.weixin_client import (
    WeixinClient,
    WeixinError,
    crypt,
)
from management_portal.features.telepus.weixin_store import chat_key
from tests.support.telepus_bridge_support import ACTOR, FACADE, make_weixin_retry_due
from tests.support.telepus_bridge_support import (
    telepus_schema as telepus_schema,  # noqa: PLC0414
)
from tests.support.telepus_weixin_test_support import ACCOUNT, incoming
from tests.support.telepus_weixin_test_support import bridge as bridge  # noqa: PLC0414

SIZE = 19_222_721


def media(size=SIZE):
    # A synthetic ISO BMFF container. No real video or external encoder required.
    header = struct.pack(">I4s4sI4s", 20, b"ftyp", b"isom", 0, b"isom")
    return header + struct.pack(">I4s", size - len(header), b"mdat") + bytes(size - len(header) - 8)


@pytest.mark.parametrize("disconnect", [False, True])
def test_failed_video_retries_as_one_original_file(bridge, monkeypatch, disconnect):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    chat = chat_key("bot")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "13")
    data = media()
    meta = {"filename": "sample", "content_type": "video/mp4"}
    reads, tickets, uploads = [], [], []

    def read(actor, item):
        reads.append(actor)
        return dict(meta, data=data)

    def transport(url, method, headers, body, timeout):
        path = urlsplit(url).path
        if path.endswith("/getuploadurl"):
            tickets.append(json.loads(body))
            raw, _ = server(url, method, headers, body, timeout)
            reply = json.loads(raw)
            reply.pop("upload_param")
            reply["upload_full_url"] = "https://test-edge.weixin.qq.com/upload?opaque=test"
            return json.dumps(reply).encode(), {}
        if path.endswith("/upload"):
            assert len(body) == 19_222_736
            assert crypt(body, server.key, decrypt=True) == data
            uploads.append(tickets[-1]["media_type"])
            if uploads[-1] == 2:
                raise WeixinError("network", "http", detail="write_tls_eof" if disconnect else "write_http_500",
                                  metrics={"phase": "write", "completed_bytes": 655360, "total_bytes": len(body),
                                           "http_status": None if disconnect else 500, "route": "host"})
        return server(url, method, headers, body, timeout)

    monkeypatch.setattr(portal, "attachments", lambda *args: [meta])
    monkeypatch.setattr(portal, "read_attachment", read)
    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "movie", "test")
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat)
    assert pending["item"]["retry_command"] == "/file 14"
    incoming(adapter, server, "/file 14", 2)
    incoming(adapter, server, "/file 14", 2)
    assert len(adapter.store.pending(chat)) == 1
    make_weixin_retry_due(adapter.router.store, ACTOR)
    adapter.flush(ACTOR)
    assert uploads == [2, 3]
    assert reads == [ACTOR, ACTOR]
    assert len({t["filekey"] for t in tickets}) == len({t["aeskey"] for t in tickets}) == 2
    assert all(t["rawsize"] == SIZE and t["rawfilemd5"] == hashlib.md5(data).hexdigest() for t in tickets)
    [item] = [msg["item_list"][0] for msg in server.sent if msg["item_list"][0]["type"] in (4, 5)]
    assert item["file_item"]["file_name"] == "sample.mp4" and item["file_item"]["len"] == str(SIZE)
    assert "文件发送失败" not in str(server.sent)
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT state,progress,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
                        (outbound_tasks.WEIXIN, pending["id"])).fetchone()
    assert row["state"] == "succeeded" and row["result_ref"]["message_id"]
    assert row["progress"]["upload_diagnostics"][0]["media_type"] == 2
    assert row["progress"]["upload_success"]["media_type"] == 3
    assert not adapter.store.pending(chat)


@pytest.mark.parametrize("extra", [0, 1])
def test_video_attachment_boundary(monkeypatch, extra):
    portal = PortalClient("weixin")
    size = ATTACHMENT_MAX_BYTES + extra
    data = media(size)

    def read(actor, command, args):
        assert command == "ReadResource" and actor == ACTOR
        assert args["max_bytes"] == ATTACHMENT_MAX_BYTES
        return {"base64": base64.b64encode(data).decode(), "content_type": "video/mp4"}

    monkeypatch.setattr(portal, "call", read)
    attachment = {"source_kind": "resource", "resource_address": "workspace_111111111111/file/test.mp4"}
    if extra:
        with pytest.raises(ValueError, match="大小限制"):
            portal.read_attachment(ACTOR, attachment)
        return
    source = portal.read_attachment(ACTOR, attachment)
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *a: {"upload_param": "test"})
    monkeypatch.setattr(client, "transport", lambda *a: (b"", {"x-encrypted-param": "test-reference"}))
    item = client.upload(source["data"], source["filename"], source["content_type"])
    assert item["type"] == 5 and item["video_item"]["video_size"] == size + 16


def test_progressing_large_video_survives_three_minutes(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(weixin_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(weixin_http, "getproxies", dict)

    class Connection:
        def __init__(self, host, port, timeout):
            self.sock = SimpleNamespace(settimeout=lambda t: None)

        def request(self, method, path, body, headers):
            length = 0
            for chunk in body:
                now[0] += 0.8
                length += len(chunk)
            assert length == int(headers["Content-Length"]) == 19_222_736

        def getresponse(self):
            return SimpleNamespace(status=200, headers={"x-encrypted-param": "reference"})

        def close(self):
            pass

    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *a: {"upload_param": "test"})
    report = {}
    item = client.upload(media(), "test.mp4", "video/mp4", report=report)
    assert item["type"] == 5 and 180 < now[0] < report["write_budget_s"]
    assert report["io_timeout_s"] == 60


def test_revoked_permission_blocks_file_retry(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    reads, uploads = [], []
    meta = {"filename": "x.mp4", "content_type": "video/mp4"}

    def read(actor, item):
        reads.append(actor)
        if len(reads) > 1:
            raise PermissionError("Access denied")
        return dict(meta, data=media(1024))

    def transport(url, method, headers, body, timeout):
        if urlsplit(url).path.endswith("/upload"):
            uploads.append(1)
            raise WeixinError("network", "http", detail="write_http_500",
                              metrics={"phase": "write", "http_status": 500})
        return server(url, method, headers, body, timeout)

    monkeypatch.setattr(portal, "attachments", lambda *args: [meta])
    monkeypatch.setattr(portal, "read_attachment", read)
    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "movie", "test")
    adapter.refresh(ACTOR)
    [job] = adapter.store.pending(chat_key("bot"))
    make_weixin_retry_due(adapter.router.store, ACTOR)
    adapter.flush(ACTOR)
    assert reads == [ACTOR, ACTOR] and uploads == [1]
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT state,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
                        (outbound_tasks.WEIXIN, job["id"])).fetchone()
    assert row["state"] == "failed" and list(row["result_ref"]) == ["notice_message_id"]
    assert not any(item["type"] in (4, 5) for msg in server.sent for item in msg["item_list"])


@pytest.mark.parametrize("number,size,phase", [(14, 2048, "write"), (15, 292998, "response")])
def test_numbered_retry_after_exhaustion_skips_failed_video_mode(bridge, monkeypatch, number, size, phase):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    chat = chat_key("bot")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", str(number - 1))
    data = media(size)
    video = {"filename": "sample.mp4", "content_type": "video/mp4"}
    monkeypatch.setattr(portal, "attachments", lambda *args: [video])
    monkeypatch.setattr(portal, "read_attachment", lambda *args: dict(video, data=data))
    requested = []

    def transport(url, method, headers, body, timeout):
        path = urlsplit(url).path
        if path.endswith("/getuploadurl"):
            requested.append(json.loads(body)["media_type"])
        if path.endswith("/upload") and len(requested) <= 3:
            written = len(body) if phase == "response" else 1024
            raise WeixinError("network", "http", detail=phase + "_http_500",
                              metrics={"phase": phase, "http_status": 500, "completed_bytes": written})
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "movie", "test")
    adapter.refresh(ACTOR)
    [job] = adapter.store.pending(chat)
    for _ in range(2):
        make_weixin_retry_due(adapter.router.store, ACTOR)
        adapter.flush(ACTOR)
    command = f"/file {number}"
    assert requested == [2, 3, 3] and command in server.sent[-1]["item_list"][0]["text_item"]["text"]
    with adapter.router.store.connect() as c:
        row = c.execute(f"SELECT state,progress,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
                        (outbound_tasks.WEIXIN, job["id"])).fetchone()
    assert row["state"] == "failed" and list(row["result_ref"]) == ["notice_message_id"]
    assert [m["phase"] for m in row["progress"]["upload_diagnostics"]] == [phase] * 3
    assert not any(item["type"] in (4, 5) for msg in server.sent for item in msg["item_list"])
    incoming(adapter, server, command, 2)
    incoming(adapter, server, command, 2)
    assert requested == [2, 3, 3, 3]
    [item] = [m["item_list"][0] for m in server.sent if m["item_list"][0]["type"] in (4, 5)]
    assert item["file_item"]["file_name"] == "sample.mp4"
    assert crypt(server.encrypted, server.key, decrypt=True) == data


@pytest.mark.parametrize("proxy,port,expected", [
    (None, 8800, ("127.0.0.1", 8800)),
    ("http://existing.invalid:8080", 8800, ("existing.invalid", 8080)),
    (None, "not-a-port", ("controlled.weixin.qq.com", 443)),
])
@pytest.mark.parametrize("numbered", [True, False])
def test_recovery_uses_only_configured_tunnel(monkeypatch, proxy, port, expected, numbered):
    calls = []
    monkeypatch.setattr(weixin_http, "setting", lambda key: port if key == "weixin_upload_retry_port" else None)
    monkeypatch.setattr(weixin_http, "getproxies", lambda: {"https": proxy} if proxy else {})
    monkeypatch.setattr(weixin_http, "proxy_bypass", lambda host: False)

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port))
            self.sock = SimpleNamespace(settimeout=lambda t: None)

        def set_tunnel(self, host, port, headers):
            assert (host, port, headers) == ("controlled.weixin.qq.com", 443, {})
            calls.append("secure")

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/upload?private=test"
            calls.append("body")

        def getresponse(self):
            return SimpleNamespace(status=200, headers={"x-encrypted-param": "test"})

        def close(self):
            pass

    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *a: {
        "upload_full_url": "https://controlled.weixin.qq.com/upload?private=test"})
    history = [{"endpoint": "full", "phase": "write", "route": "host", "socket_family": "ipv4", "http_status": 500}]
    report = {}
    item = client.upload(media(1024), "x" * 200, "video/mp4", retry=0 if numbered else 1,
                         history=[] if numbered else history, retry_failed_file=numbered, report=report)
    assert item["file_item"]["file_name"] == "x" * 176 + ".mp4"
    assert "private" not in str(report)
    assert calls == ([expected, "body"] if expected[1] == 443 else [expected, "secure", "body"])


def test_repeated_early_500_on_numbered_file_stops_and_preserves_retry(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    chat = chat_key("bot")
    store = adapter.router.store
    token = store.create_attachment_delivery(chat_id=chat, telegram_user_id="scanner", portal_actor=ACTOR,
                                             source_message_id="test", attachment={"filename": "movie.mp4"})
    store.mark_attachment_failed(token, "iLink cdn_upload: network (write_http_500)")
    store.set_meta("weixin-control:" + chat + ":/file:14", "att:" + token)
    data = media()
    monkeypatch.setattr(portal, "read_attachment", lambda *a: {
        "filename": "movie.mp4", "data": data, "content_type": "video/mp4"})
    monkeypatch.setattr(weixin_http, "setting", lambda *a: None)
    seen = []

    def transport(url, method, headers, body, timeout):
        if urlsplit(url).path.endswith("/getuploadurl"):
            server(url, method, headers, body, timeout)
            return json.dumps({"upload_full_url": "https://controlled.weixin.qq.com/upload"}).encode(), {}
        if urlsplit(url).path.endswith("/upload"):
            seen.append(len(body))
            if len(seen) < 3:
                raise WeixinError("network", "http", detail="write_http_500", metrics={
                    "phase": "write", "http_status": 500, "route": "host", "local_tag": "same",
                    "peer_tag": str(len(seen)), "total_bytes": len(body), "completed_bytes": 524288,
                    "elapsed_ms": 48461 if len(seen) == 1 else 42576, "connect_ms": 1048, "write_budget_s": 294})
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    incoming(adapter, server, "/file 14", 2)
    [job] = adapter.store.pending(chat)
    make_weixin_retry_due(store, ACTOR)
    adapter.flush(ACTOR)
    assert not adapter.store.pending(chat)
    assert seen == [19_222_736, 19_222_736]
    with store.connect() as c:
        row = c.execute(f"SELECT state,progress,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
                        (outbound_tasks.WEIXIN, job["id"])).fetchone()
    assert row["state"] == "failed" and row["result_ref"]["notice_message_id"]
    assert row["progress"]["retry_stop"] == "repeated_cdn_write_500"
    notice = server.sent[-1]["item_list"][0]["text_item"]["text"]
    assert "上传连续中断" in notice and "/file 14" in notice
    incoming(adapter, server, "/file 14", 2)
    assert len(seen) == 2
    incoming(adapter, server, "/file 14", 3)
    assert len(seen) == 3 and server.sent[-1]["item_list"][0]["type"] == 4
    assert crypt(server.encrypted, server.key, decrypt=True) == data


def test_keep_retry_when_another_route_or_recovery_is_possible(monkeypatch):
    sample = {"phase": "write", "route": "host", "endpoint": "full", "alternate_available": False,
              "media_type": 3, "http_status": 500, "peer_tag": "a", "local_tag": "same", "total_bytes": 19_222_736,
              "completed_bytes": 524288, "elapsed_ms": 48461, "connect_ms": 1048, "write_budget_s": 294}
    second = dict(sample, peer_tag="b")
    monkeypatch.setattr(weixin_http, "setting", lambda *a: 8800)
    assert not weixin_http.repeated_stalled_upload([sample, second])
    monkeypatch.setattr(weixin_http, "setting", lambda *a: None)
    for change in ({"peer_tag": "a"}, {"local_tag": "other"}, {"alternate_available": True},
                   {"elapsed_ms": 2000}, {"completed_bytes": 10_000_000}, {"connect_ms": None},
                   {"route": "retry_proxy"}, {"phase": "response"}, {"http_status": 503}):
        assert not weixin_http.repeated_stalled_upload([sample, {**second, **change}])


def test_small_video_cdn_500_recovers_on_distinct_dns_network(monkeypatch):
    """A fast TLS handshake on the failing network is not an upload receipt."""
    host = "controlled.weixin.qq.com"
    failing = [f"192.0.2.{i}" for i in range(1, 6)]
    healthy = ["198.51.100.1", "203.0.113.1"]
    data = media(292998)
    tickets, posts, results = [], [], []
    now = [0.0]

    def ticket(operation, payload):
        assert operation == "getuploadurl" and payload["rawsize"] == len(data)
        tickets.append(payload)
        return {"upload_full_url": f"https://{host}/upload?ticket=private{len(tickets)}"}

    class Peer(socket.socket):
        def getpeername(self):
            return self.ip, 443

    class Connection:
        sock = None

        def __init__(self, name, port, timeout):
            assert (name, port) == (host, 443)
            self.host, self.port, self.timeout = name, port, timeout

        def connect(self):
            self.sock = Peer()
            self.sock.ip = self._create_connection((host, 443), self.timeout, None)

        def request(self, method, path, body, headers):
            assert method == "POST" and path == f"/upload?ticket=private{len(tickets)}"
            assert headers["Content-Length"] == "293008"
            assert crypt(b"".join(body), bytes.fromhex(tickets[-1]["aeskey"]), decrypt=True) == data
            posts.append(self.sock.ip)
            now[0] += 0.25

        def getresponse(self):
            if self.sock.ip in failing:
                now[0] += 20
                return SimpleNamespace(status=500, headers={"X-Error-Message": "read body timeout private-url"})
            return SimpleNamespace(status=200, headers={"x-encrypted-param": "reference"})

        def close(self):
            if self.sock:
                self.sock.close()

    monkeypatch.setattr(weixin_http, "getproxies", dict)
    monkeypatch.setattr(weixin_http, "setting", lambda *args: None)
    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    monkeypatch.setattr(weixin_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kw: [
        (socket.AF_INET, 1, 6, "", (ip, 443)) for ip in failing + healthy])
    monkeypatch.setattr(socket, "create_connection", lambda addr, *args: addr[0])
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", ticket)
    for retry in range(3):
        try:
            item = client.upload(data, "clip.mp4", "video/mp4", retry=retry, history=results, scope="case")
        except WeixinError as exc:
            results.append(exc.metrics)
        else:
            break
    assert len(posts) == 2 and posts[0] in failing and posts[1] in healthy
    assert [t["media_type"] for t in tickets] == [2, 3]
    assert item["type"] == 4 and item["file_item"]["file_name"] == "clip.mp4"
    [failure] = results
    assert failure["phase"] == "response" and failure["completed_bytes"] == 293008
    assert failure["write_ms"] == 250 and failure["response_wait_ms"] == 20000
    assert failure["http_status"] == 500 and failure["cdn_error"] == "timeout"
    assert not failure["timed_out"] and failure["exception"] is None
    assert "private" not in str(failure) and posts[0] not in str(failure)


def test_small_video_upload_preserves_complete_signed_query(monkeypatch):
    seen = []

    def transport(url, method, headers, body, timeout):
        seen.append(url)
        return b"", {"x-encrypted-param": "reference"}

    original = "https://controlled.weixin.qq.com/upload?opaque=signature/"
    client = WeixinClient(ACCOUNT, transport=transport)
    monkeypatch.setattr(client, "request", lambda *args: {"upload_full_url": original})
    client.upload(media(292998), "clip.mp4", "video/mp4")
    assert seen == [original]
