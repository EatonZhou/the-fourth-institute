"""Synthetic attachment sources for Telepus, without a channel connection.

:module: platform.core
"""
import base64

import pytest

from management_portal.features.telepus.portal_client import ATTACHMENT_MAX_BYTES, PortalClient


RESIDENT = "resident_111111111111"
ADDRESS = "workspace_222222222222/file/"
PDF = b"%PDF-1.4\n%\xff\xfe\n%%EOF\n"


def test_resource_pdf_with_encoded_link_and_plain_label(monkeypatch):
    client = PortalClient("weixin")
    address = ADDRESS + "folder/report%20final.pdf"
    calls = []

    def call(actor, instruction, arguments):
        calls.append((actor, instruction, arguments))
        if instruction == "GetResident":
            return {"resident": {}}
        return {"name": "report final.pdf", "content_type": "application/pdf",
                "base64": base64.b64encode(PDF).decode("ascii")}

    monkeypatch.setattr(client, "call", call)
    message = {"content_parts": [{"type": "text", "text": f"[研究报告]({address})"}]}
    attachment, = client.attachments("alice", RESIDENT, message)
    loaded = client.read_attachment("alice", attachment)
    assert calls == [
        ("alice", "GetResident", {"resident_id": RESIDENT}),
        ("alice", "ReadResource", {"address": address, "max_bytes": ATTACHMENT_MAX_BYTES}),
    ]
    assert loaded == {"filename": "研究报告.pdf", "data": PDF, "size": len(PDF),
                      "content_type": "application/pdf", "source_kind": "resource"}


@pytest.mark.parametrize(("label", "metadata", "expected"), [
    ("附件说明", {"name": "result.pdf"}, "附件说明.pdf"),
    ("报告 v1.2", {"content_type": "application/pdf; version=1.4"}, "报告 v1.2.pdf"),
    ("a" * 180, {"content_type": "application/pdf"}, "a" * 176 + ".pdf"),
    ("保留.PDF", {"name": "result.pdf"}, "保留.PDF"),
])
def test_read_queued_resource_uses_current_file_metadata(monkeypatch, label, metadata, expected):
    client = PortalClient("weixin")
    monkeypatch.setattr(client, "call", lambda *args: {**metadata, "text": "synthetic data"})
    attachment = {"source_kind": "resource", "resource_address": ADDRESS + "export", "filename": label}
    loaded = client.read_attachment("alice", attachment)
    assert loaded["filename"] == expected
    assert loaded["data"] == b"synthetic data"


def test_pdf_without_filename_or_mime_hint(monkeypatch):
    client = PortalClient("weixin")
    monkeypatch.setattr(client, "call", lambda *args: {
        "content_type": "application/octet-stream", "base64": base64.b64encode(PDF).decode("ascii"),
    })
    loaded = client.read_attachment("alice", {"source_kind": "resource", "resource_address": ADDRESS + "export"})
    assert loaded["filename"] == "export.pdf"
    assert loaded["content_type"] == "application/pdf"
    assert loaded["data"] == PDF


@pytest.mark.parametrize(("label", "expected"), [
    ("附件：报告", "报告.pdf"),
    ("附件：" + "文" * 200 + ".pdf", "文" * 176 + ".pdf"),
    ("下载", "a" * 176 + ".pdf"),
])
def test_local_pdf_name_survives_discovery_and_read(tmp_path, monkeypatch, label, expected):
    client = PortalClient("weixin")
    path = tmp_path / ("a" * 200 + ".pdf")
    path.write_bytes(PDF)
    monkeypatch.setattr(client, "resident", lambda *args: {"default_cwd": str(tmp_path)})
    message = {"content_parts": [{"type": "text", "text": f"[{label}]({path.name})"}]}
    attachment, = client.attachments("alice", RESIDENT, message)
    loaded = client.read_attachment("alice", attachment)
    assert loaded["filename"] == expected
    assert loaded["content_type"] == "application/pdf"
    assert loaded["data"] == PDF
    monkeypatch.setattr(client, "resident", lambda *args: {})
    with pytest.raises(PermissionError):
        client.read_attachment("alice", attachment)


def test_non_pdf_resource_retains_name_and_bytes(monkeypatch):
    client = PortalClient("telegram")
    monkeypatch.setattr(client, "call", lambda *args: {"name": "notes.txt", "text": "notes"})
    attachment = {"source_kind": "resource", "resource_address": ADDRESS + "notes.txt", "filename": "notes.txt"}
    loaded = client.read_attachment("alice", attachment)
    assert loaded["filename"] == "notes.txt"
    assert loaded["data"] == b"notes"


def test_resource_limit_and_access_failures_propagate(monkeypatch):
    client = PortalClient("weixin")
    attachment = {"source_kind": "resource", "resource_address": ADDRESS + "export.pdf"}

    def read(actor, instruction, arguments):
        if actor == "alice":
            return {"download_url": "/synthetic"}
        raise PermissionError("denied")

    monkeypatch.setattr(client, "call", read)
    with pytest.raises(PermissionError, match="denied"):
        client.read_attachment("bob", attachment)
    with pytest.raises(ValueError, match="大小限制"):
        client.read_attachment("alice", attachment)
