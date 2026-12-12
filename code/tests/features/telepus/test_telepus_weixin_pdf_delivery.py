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


def pdf_bytes():
    # A valid PDF with a synthetic image; pad its trailing whitespace to the observed size.
    f = BytesIO()
    Image.effect_noise((1100, 1100), 90).convert("RGB").save(f, "PDF")
    before, marker, after = f.getvalue().rpartition(b"startxref")
    assert marker
    padding = 1198535 - len(f.getvalue())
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
                raise WeixinError("network", "http", detail="write_tls")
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
