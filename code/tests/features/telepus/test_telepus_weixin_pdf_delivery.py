"""Isolated Weixin delivery and authenticated Portal fallback.

:module: platform.core
"""
import socket
import ssl
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

import pytest
from PIL import Image

from management_portal.features.telepus import outbound_tasks, weixin_http
from management_portal.features.telepus.portal_client import PortalClient
from management_portal.features.telepus.weixin_client import (
    WeixinClient,
    WeixinError,
    crypt,
)
from management_portal.features.telepus.weixin_store import chat_key
from management_portal.resources import isa
from tests.support.runtime_configuration_support import configure_option
from tests.support.security_http_support import session_urlopen
from tests.support.telepus_bridge_support import ACTOR, FACADE, make_weixin_retry_due
from tests.support.telepus_bridge_support import (
    telepus_schema as telepus_schema,  # noqa: PLC0414
)
from tests.support.telepus_weixin_test_support import ACCOUNT, incoming
from tests.support.telepus_weixin_test_support import bridge as bridge  # noqa: PLC0414
from tests.support.workspace_resource_content_test_support import WORKSPACE
from tests.support.workspace_resource_content_test_support import (
    resource_http as resource_http,  # noqa: PLC0414
)
from tests.support.workspace_resource_content_test_support import (
    workspace as workspace,  # noqa: PLC0414
)


def pdf_bytes(size=1198535):
    # A valid PDF with a synthetic image; pad its trailing whitespace to the observed size.
    f = BytesIO()
    side = 1100 if size == 1198535 else 320
    Image.effect_noise((side, side), 90).convert("RGB").save(f, "PDF")
    before, marker, after = f.getvalue().rpartition(b"startxref")
    assert marker
    padding = size - len(f.getvalue())
    assert padding > 0
    return before + b"\n" * padding + marker + after


def test_retry_rotates_reachable_peers_with_unroutable_ipv6(monkeypatch):
    """Unreachable IPv6 entries must not consume every retry's address rotation."""
    data = pdf_bytes()
    client = WeixinClient(ACCOUNT)
    attempts, keys, written = [], [], []

    def ticket(operation, payload):
        keys.append(bytes.fromhex(payload["aeskey"]))
        return {"upload_param": "test-ticket"}

    monkeypatch.setattr(client, "request", ticket)
    addresses = ["2001:db8::1", "2001:db8::2", "2001:db8::3", "192.0.2.1", "192.0.2.2", "192.0.2.3"]

    def resolve(host, port, **kwargs):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, 1, 6, "", (ip, port)) for ip in addresses]

    def connect(address, timeout, source):
        if ":" in address[0]:
            raise OSError("no IPv6 route")
        attempts.append(address[0])
        return object()

    class Connection:
        sock = None

        def __init__(self, host, port, timeout):
            self.address = (host, port)

        def connect(self):
            self._create_connection(self.address, self.timeout, None)

        def request(self, method, path, body, headers):
            assert method == "POST" and int(headers["Content-Length"]) == 1198544
            encrypted = bytearray()
            for chunk in body:
                encrypted.extend(chunk)
                if attempts[-1] == addresses[3] and len(encrypted) >= 524288:
                    raise ssl.SSLEOFError("sensitive-test-detail")
            written.append(crypt(bytes(encrypted), keys[-1], decrypt=True))

        def getresponse(self):
            return SimpleNamespace(status=200, headers={"x-encrypted-param": "receipt"})

        def close(self):
            pass

    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    monkeypatch.setattr(weixin_http.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(weixin_http.socket, "create_connection", connect)
    for retry in range(3):
        try:
            result = client.upload(data, "report.pdf", "application/pdf", retry=retry)
        except WeixinError as error:
            assert "write_tls" in str(error) and "sensitive" not in str(error)
        else:
            assert result["file_item"]["file_name"] == "report.pdf"
            break
    assert attempts == addresses[3:5] and written == [data]


def test_same_size_pdf_cdn_failure_portal_download_and_numbered_resend(
    bridge, workspace, resource_http, monkeypatch,
):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    base, _ = resource_http
    chat = chat_key("bot")
    data = pdf_bytes()
    assert len(data) == 1198535
    name = "自建 测试+100%.pdf"
    (workspace.root / name).write_bytes(data)
    address = WORKSPACE + "/file/" + quote(name, safe="")
    client = PortalClient("weixin")
    configure_option("PORTAL_PUBLIC_ORIGIN", "https://portal.example")
    reads = []

    def call(actor, instruction, arguments):
        assert actor == ACTOR
        if instruction == "GetResident":
            return {"resident": {}}
        assert instruction == "ReadResource" and arguments["address"] == address
        reads.append(bool(arguments.get("meta_only")))
        return isa.read_resource(SimpleNamespace(argument=arguments.get, caller=actor))

    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(portal, "attachments", client.attachments)
    monkeypatch.setattr(portal, "read_attachment", client.read_attachment)
    monkeypatch.setattr(portal, "attachment_download_url", client.attachment_download_url)
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "sample", f"[测试文件]({address})")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "8")
    attempts = []

    def transport(url, method, headers, body, timeout):
        if headers.get("Content-Type") == "application/octet-stream":
            attempts.append(len(body))
            assert crypt(body, server.key, decrypt=True) == data
            if len(attempts) <= 3:
                raise WeixinError("network", "http", detail="write_tls", metrics={
                    "phase": "write", "completed_bytes": 65536 * len(attempts), "total_bytes": len(body),
                    "timed_out": False, "route": "host", "exception": "SSLError",
                })
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat)
    for _ in range(2):
        make_weixin_retry_due(adapter.router.store, ACTOR)
        adapter.flush(ACTOR)
    assert attempts == [1198544] * 3
    with adapter.router.store.connect() as conn:
        record = conn.execute(f"SELECT state,progress,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
                              (outbound_tasks.WEIXIN, pending["id"])).fetchone()
    assert record["state"] == "failed" and record["result_ref"]["notice_message_id"]
    assert record["progress"]["upload_failures"] == ["iLink cdn_upload: network (write_tls)"] * 3
    samples = record["progress"]["upload_diagnostics"]
    assert [(m["attempt"], m["completed_bytes"]) for m in samples] == [(1, 65536), (2, 131072), (3, 196608)]
    assert all(m["route"] == "host" and not m["timed_out"] for m in samples)
    assert not any(m["item_list"][0]["type"] == 4 for m in server.sent)
    notice = server.sent[-1]["item_list"][0]["text_item"]["text"]
    assert "/file 9" in notice and "https://portal.example/api/resources/content?" in notice
    assert reads == [False, False, False, True]
    path = notice.split("https://portal.example", 1)[1].splitlines()[0]
    assert urlsplit(path).path == "/api/resources/content"
    with session_urlopen(base + path) as response:
        assert response.headers["Content-Disposition"].startswith("attachment;")
        assert response.read() == data
    del workspace.grants[(ACTOR, WORKSPACE)]
    with pytest.raises(HTTPError) as denied:
        session_urlopen(base + path)
    assert denied.value.code in (403, 404)
    workspace.grants[(ACTOR, WORKSPACE)] = "@contributor"
    incoming(adapter, server, "/file 9", 2)
    incoming(adapter, server, "/file 9", 2)
    assert len(attempts) == 4
    [file] = [m["item_list"][0]["file_item"] for m in server.sent if m["item_list"][0]["type"] == 4]
    assert file["file_name"].endswith(".pdf")
    assert not adapter.store.pending(chat)


@pytest.mark.parametrize("origin", ["", "http://portal.example", "https://a@portal.example", "https://portal.example/?token=x"])
def test_no_attachment_url_without_secure_origin(monkeypatch, origin):
    configure_option("PORTAL_PUBLIC_ORIGIN", origin)
    client = PortalClient("weixin")
    monkeypatch.setattr(client, "call", lambda *args: pytest.fail("unnecessary metadata lookup"))
    assert not client.attachment_download_url(ACTOR, {"source_kind": "resource", "resource_address": WORKSPACE + "/file/s.pdf"})


def test_no_external_url_or_local_path_in_failure_hint(monkeypatch):
    configure_option("PORTAL_PUBLIC_ORIGIN", "https://portal.example")
    client = PortalClient("weixin")
    monkeypatch.setattr(client, "call", lambda *args: {"content_url": "https://untrusted.invalid/secret"})
    assert not client.attachment_download_url(ACTOR, {"source_kind": "resource", "resource_address": WORKSPACE + "/file/s.pdf"})
    assert not client.attachment_download_url(ACTOR, {"source_kind": "local_file", "path": "/private/test.pdf"})


def test_tls_write_failure_preserves_early_cdn_rejection(monkeypatch):
    """Do not discard a definitive HTTP rejection if the TLS write failed first."""
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *args: {"upload_param": "sensitive-ticket"})
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    responses = []

    class EarlyResponse:
        def __init__(self, *args, **kwargs):
            self.sock = SimpleNamespace(settimeout=lambda _: None, family=socket.AF_INET)

        def request(self, method, path, body, headers):
            assert method == "POST" and "sensitive-ticket" in path
            chunks = iter(body)
            next(chunks)
            next(chunks)
            raise ssl.SSLEOFError("sensitive-upstream-message")

        def getresponse(self):
            responses.append(1)
            return SimpleNamespace(status=413)

        def close(self):
            pass

    monkeypatch.setattr(weixin_http, "HTTPSConnection", EarlyResponse)
    with pytest.raises(WeixinError) as raised:
        client.upload(pdf_bytes(), "sample.pdf", "application/pdf")
    error = raised.value
    assert error.code == "http_rejected" and responses == [1]
    assert error.metrics["phase"] == "write" and error.metrics["http_status"] == 413
    assert error.metrics["completed_bytes"] == 65536
    assert error.metrics["exception"] == "SSLEOFError"
    assert "sensitive" not in str(error) + str(error.metrics)


@pytest.mark.parametrize("cutoff", [131072, 458752, 655360, 524288])
def test_pdf_tls_partial_disconnect_and_recovery(tmp_path, monkeypatch, cutoff):
    """Exercise a real TLS socket with a local test certificate and no Internet requests."""
    import datetime
    import json
    from http.client import HTTPSConnection
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(minutes=1))
                   .not_valid_after(now + datetime.timedelta(hours=1))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                   .sign(key, hashes.SHA256()))
    cert_file, key_file = tmp_path / "loopback.pem", tmp_path / "loopback-key.pem"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    trust = ssl.create_default_context(cafile=str(cert_file))
    received, hosts = [], []
    reject = cutoff != 131072
    full_only = cutoff == 524288
    fast_received, slower_closed = Event(), Event()
    tried = []

    class Peer(BaseHTTPRequestHandler):
        def do_POST(self):
            if not received:
                received.append(self.rfile.read(cutoff))
                if reject:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                self.close_connection = True
                return
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            fast_received.set()
            self.send_response(200)
            self.send_header("X-Encrypted-Param", "local-reference")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    client = WeixinClient(ACCOUNT)
    data = pdf_bytes()
    keys = []

    def ticket(operation, payload):
        keys.append(bytes.fromhex(payload["aeskey"]))
        if full_only:
            return {"upload_full_url": "https://test-edge.weixin.qq.com/upload"}
        return {"upload_param": "test-only", "upload_full_url": "https://test-edge.weixin.qq.com/upload"}

    def dial(address, timeout, source, *, retry, scope, previous):
        sock = socket.create_connection(server.server_address, timeout)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
        return sock

    monkeypatch.setattr(client, "request", ticket)
    def connect(host, port, timeout):
        hosts.append(host)
        return HTTPSConnection("localhost", server.server_port, timeout=timeout, context=trust)

    monkeypatch.setattr(weixin_http, "HTTPSConnection", connect)
    if full_only:
        # The first fresh peer remains slow. Never send credentials or a POST
        # on it when a different peer has completed the verified handshake.
        peers = ["127.0.0.1", "127.0.0.2", "127.0.0.3"]

        def resolve(host, port, **kwargs):
            assert host == "localhost"
            return [(socket.AF_INET, 1, 6, "", (ip, port)) for ip in peers]

        def local_socket(addr, timeout, source_address):
            ip, port = addr
            assert ip in peers and port == server.server_port
            tried.append(ip)
            if ip == peers[1]:
                fast_received.wait(2)
            sock = socket.socket()
            sock.settimeout(timeout)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
            sock.connect(server.server_address)
            return sock

        class LocalTLS(HTTPSConnection):
            def connect(self):
                super().connect()
                self.slower = fast_received.is_set()

            def close(self):
                super().close()
                if getattr(self, "slower", False):
                    slower_closed.set()

        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        monkeypatch.setattr(socket, "create_connection", local_socket)
        monkeypatch.setattr(weixin_http, "HTTPSConnection", lambda host, port, timeout:
                            LocalTLS("localhost", server.server_port, timeout=timeout, context=trust))
    else:
        monkeypatch.setattr(weixin_http, "_dial_upload", dial)
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    try:
        with pytest.raises(WeixinError) as raised:
            client.upload(data, "local.pdf", "application/pdf", scope="controlled")
        metrics = raised.value.metrics
        print("loopback TLS:", json.dumps(metrics, sort_keys=True))
        assert metrics["phase"] == "write" and not metrics["timed_out"]
        assert metrics["peer_tag"] == metrics["local_tag"] == weixin_http._node_tag("controlled", "127.0.0.1")
        assert "127.0.0.1" not in str(metrics)
        assert 0 < metrics["completed_bytes"] < metrics["total_bytes"] == 1198544
        assert metrics["io_timeout_s"] == 60 and metrics["write_budget_s"] == 180
        assert metrics["http_status"] == (500 if reject else None) and metrics["socket_family"] == "ipv4"
        report = {}
        item = client.upload(data, "local.pdf", "application/pdf", retry=1, history=[metrics], scope="controlled",
                             report=report)
        assert report["completed_bytes"] == report["total_bytes"] == 1198544
        assert report["http_status"] == 200 and report["attempt"] == 2
        assert not any(x in str(report) for x in ("127.0.0.", "local.pdf", "local-reference", "test-only"))
        if full_only:
            assert report["tls_candidates"] == 2 and report["endpoint"] == "full"
            assert tried[0] == peers[0] and sorted(tried[1:]) == peers[1:]
            assert slower_closed.wait(2)
        else:
            assert hosts == ["test-edge.weixin.qq.com", "novac2c.cdn.weixin.qq.com" if reject else "test-edge.weixin.qq.com"]
        assert item["file_item"]["file_name"] == "local.pdf"
        assert [len(body) for body in received] == [cutoff, 1198544]
        assert crypt(received[1], keys[1], decrypt=True) == data
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_cdn_proxy_timeout_reports_unknown_byte_count(monkeypatch):
    from management_portal.features.telepus import weixin_client

    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *args: {"upload_param": "private-ticket"})
    monkeypatch.setattr(weixin_http, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(weixin_http, "getproxies", lambda: {"https": "https://proxy.invalid"})

    def timed_out(*args, **kwargs):
        raise TimeoutError("private-ticket")

    monkeypatch.setattr(weixin_client, "urlopen", timed_out)
    with pytest.raises(WeixinError) as failure:
        client.upload(b"test", "file.pdf", "application/pdf")
    sample = failure.value.metrics
    assert sample["route"] == "proxy" and sample["phase"] == "proxy" and sample["timed_out"]
    assert sample["completed_bytes"] is None and sample["exception"] == "TimeoutError"
    assert "private-ticket" not in str(sample) + str(failure.value)


@pytest.mark.parametrize("phase,size", [("write", 1198535), ("response", 151412)])
def test_write_500_switches_ticket_route_without_replaying_message(bridge, monkeypatch, phase, size):
    import json

    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    chat = chat_key("bot")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "10")
    data = pdf_bytes(size)
    source = {"filename": "sample.pdf", "content_type": "application/pdf"}
    monkeypatch.setattr(portal, "attachments", lambda *args: [source])
    monkeypatch.setattr(portal, "read_attachment", lambda *args: dict(source, data=data))
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "example", "PDF")
    hosts, tickets = [], []

    def transport(url, method, headers, body, timeout):
        target = urlsplit(url)
        if target.path.endswith("/getuploadurl"):
            raw, _ = server(url, method, headers, body, timeout)
            tickets.append(json.loads(body)["filekey"])
            ticket = json.loads(raw)
            ticket["upload_full_url"] = "https://test-edge.weixin.qq.com/upload?opaque=private"
            return json.dumps(ticket).encode(), {}
        if target.path.endswith("/upload"):
            hosts.append(target.hostname)
            assert len(body) == (size // 16 + 1) * 16 and crypt(body, server.key, decrypt=True) == data
            if target.hostname == "test-edge.weixin.qq.com":
                raise WeixinError("network", "http", detail=phase + "_http_500", metrics={
                    "phase": phase, "http_status": 500, "exception": "SSLEOFError" if phase == "write" else "OSError",
                    "completed_bytes": 655360 if phase == "write" else len(body), "total_bytes": len(body), "timed_out": False,
                })
            assert "encrypted_query_param=test-upload" in target.query and tickets[-1] in target.query
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    [pending] = adapter.store.pending(chat)
    assert pending["item"]["retry_command"] == "/file 11"
    make_weixin_retry_due(adapter.router.store, ACTOR)
    adapter.flush(ACTOR)
    assert hosts == ["test-edge.weixin.qq.com", "novac2c.cdn.weixin.qq.com"]
    assert len(set(tickets)) == 2
    [file] = [m["item_list"][0]["file_item"] for m in server.sent if m["item_list"][0]["type"] == 4]
    assert file["file_name"] == "sample.pdf" and not adapter.store.pending(chat)
    assert "文件发送失败" not in str(server.sent)


def test_changed_dns_prioritizes_untried_peer_within_same_task(monkeypatch):
    # After DNS reorder or a failed TCP dial, the normal second choice is
    # precisely the node which just aborted the first write.
    addresses = ["192.0.2.1", "192.0.2.2"]
    failed = weixin_http._node_tag("job", addresses[1])
    assert failed != weixin_http._node_tag("other", addresses[1])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, 1, 6, "", (ip, 443)) for ip in addresses])
    monkeypatch.setattr(socket, "create_connection", lambda addr, *a: addr[0])
    assert weixin_http._dial_upload(("cdn.weixin.qq.com", 443), 15, None, retry=1,
                                    scope="job", previous=[failed]) == addresses[0]


def test_full_and_lite_keep_separate_notices_and_receipts(bridge, monkeypatch):
    adapter, server, portal, _ = bridge
    incoming(adapter, server)
    chat = chat_key("bot")
    adapter.router.store.set_meta("weixin-counter:" + chat + ":/file", "11")
    pdfs = {"original.pdf": pdf_bytes(), "lite.pdf": pdf_bytes(151412)}
    files = [{"filename": name, "content_type": "application/pdf"} for name in pdfs]
    monkeypatch.setattr(portal, "attachments", lambda *args: files)
    monkeypatch.setattr(portal, "read_attachment", lambda actor, item: dict(item, data=pdfs[item["filename"]]))
    portal.answer(FACADE, portal.delivered[0][2]["message_id"], "paired", "PDF")
    attempts = []

    def transport(url, method, headers, body, timeout):
        if urlsplit(url).path.endswith("/upload"):
            attempts.append(len(body))
            if len(attempts) <= 4:
                stage = "write" if len(attempts) <= 3 else "response"
                raise WeixinError("network", "http", detail=stage + "_http_500",
                                  metrics={"phase": stage, "http_status": 500})
        return server(url, method, headers, body, timeout)

    adapter._client_factory = lambda account: WeixinClient(account, transport=transport)
    adapter.refresh(ACTOR)
    pending = adapter.store.pending(chat)
    assert [p["item"]["retry_command"] for p in pending] == ["/file 12", "/file 13"]
    for _ in range(3):
        make_weixin_retry_due(adapter.router.store, ACTOR)
        adapter.flush(ACTOR)
    assert not adapter.store.pending(chat)
    assert attempts == [1198544] * 3 + [151424] * 2
    with adapter.router.store.connect() as conn:
        failed, sent = [conn.execute(
            f"SELECT state,progress,result_ref FROM {outbound_tasks.table()} WHERE kind=? AND task_id=?",
            (outbound_tasks.WEIXIN, job["id"])).fetchone() for job in pending]
    assert failed["state"] == "failed" and list(failed["result_ref"]) == ["notice_message_id"]
    assert "upload_success" not in failed["progress"]
    assert sent["state"] == "succeeded" and list(sent["result_ref"]) == ["message_id"]
    assert sent["result_ref"]["message_id"] != failed["result_ref"]["notice_message_id"]
    assert sent["progress"]["upload_diagnostics"][0]["phase"] == "response"
    assert sent["progress"]["upload_success"]["attempt"] == 2
    assert "/file 12" in server.sent[-2]["item_list"][0]["text_item"]["text"]
    assert server.sent[-1]["item_list"][0]["file_item"]["file_name"] == "lite.pdf"
    assert crypt(server.encrypted, server.key, decrypt=True) == pdfs["lite.pdf"]
    incoming(adapter, server, "/file 12", 2)
    incoming(adapter, server, "/file 12", 2)
    assert attempts[5:] == [1198544]
    assert crypt(server.encrypted, server.key, decrypt=True) == pdfs["original.pdf"]


def test_no_alternate_when_ticket_absent_or_untrusted(monkeypatch):
    import json

    calls = []
    reply = {"upload_full_url": "https://test-edge.weixin.qq.com/upload?private=one"}

    def transport(url, method, headers, body, timeout):
        if url.endswith("/getuploadurl"):
            return json.dumps(reply).encode(), {}
        calls.append(urlsplit(url).hostname)
        return b"", {"x-encrypted-param": "reference"}

    client = WeixinClient(ACCOUNT, transport=transport)
    prior = [{"endpoint": "full", "phase": "write", "http_status": 500}]
    client.upload(b"test", "sample.pdf", "application/pdf", retry=1, history=prior)
    reply.update(upload_full_url="https://outside.invalid/upload", upload_param="new")
    with pytest.raises(WeixinError, match="invalid_host"):
        client.upload(b"test", "sample.pdf", "application/pdf", retry=1, history=prior)
    assert calls == ["test-edge.weixin.qq.com"]


def test_retry_tls_candidates_fail_before_serial_fallback(monkeypatch):
    host = "test-edge.weixin.qq.com"
    peers = ["192.0.2.1", "192.0.2.2", "192.0.2.3"]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, 1, 6, "", (ip, 443)) for ip in peers])
    closed, dialed, posted = [], [], []

    class Connection:
        sock = None

        def __init__(self, name, port, timeout):
            assert name == host and port == 443
            self.host, self.port, self.timeout = name, port, timeout

        def connect(self):
            self.ip = self._create_connection((host, 443), self.timeout, None)
            dialed.append(self.ip)
            if self.ip != peers[0]:
                raise ssl.SSLError("TLS handshake unavailable")

        def request(self, method, path, body, headers):
            posted.append((self.ip, method))

        def getresponse(self):
            return SimpleNamespace(status=200, headers={"x-encrypted-param": "reference"})

        def close(self):
            closed.append(self.ip)

    monkeypatch.setattr(socket, "create_connection", lambda addr, *args: addr[0])
    monkeypatch.setattr(weixin_http, "HTTPSConnection", Connection)
    monkeypatch.setattr(weixin_http, "getproxies", dict)
    client = WeixinClient(ACCOUNT)
    monkeypatch.setattr(client, "request", lambda *args: {"upload_full_url": f"https://{host}/upload"})
    history = [{"endpoint": "full", "route": "host", "phase": "response", "http_status": 500,
                "socket_family": "ipv4", "peer_tag": weixin_http._node_tag("job", peers[0])}]
    client.upload(b"example", "example.pdf", "application/pdf", scope="job", history=history, retry=1)
    assert sorted(dialed) == sorted(closed) == peers
    assert posted == [(peers[0], "POST")]
