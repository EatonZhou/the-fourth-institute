"""Workspace 文件预览与原始下载的原生路径及内存边界。

:module: resident.conversation
:design: decision_61e50306cc79
:profiles: local.fixture
:risk: no-external-side-effects
"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from management_common.filesystem_paths import filesystem_path
from management_portal.web import http_files
from management_portal.society_service import workspace_domain


def authorize(monkeypatch, root):
    monkeypatch.setattr(workspace_domain, '_authorize_link_path', lambda path, actor:
                        workspace_domain._LinkFileAuthorization(root, False, 'fixture'))
    monkeypatch.setattr(workspace_domain, '_preview_root', lambda path: root)


def test_long_binary_preview_keeps_logical_identity_without_reading_payload(tmp_path, monkeypatch):
    """长路径只在I/O转换，二进制预览不读取完整附件。"""
    from management_portal.resources.workspace import files

    root = tmp_path
    folder = root.joinpath(*(['组合路径-' + 'guitar' * 8] * 5))
    filesystem_path(folder).mkdir(parents=True)
    target = folder / '配对参考.zip'
    filesystem_path(target).write_bytes(b'known-attachment')
    assert len(str(target)) > 260
    authorize(monkeypatch, root)
    native_open = Path.open

    def reject_payload(path, *args, **kwargs):
        if path.name == target.name:
            raise AssertionError('binary metadata preview must not open attachment bytes')
        return native_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', reject_payload)
        patch.setattr(files, 'open_linked_file', reject_payload)
        result = workspace_domain.get_workspace_link_file(str(target), actor='fixture')
    assert result['path'] == str(target)
    assert result['entry']['size'] == len(b'known-attachment')
    assert result['binary'] and not result['content']
    assert not result['path'].startswith('\\\\?\\')
    returned = workspace_domain.resolve_workspace_link_file_path(str(target), actor='fixture')
    raw = http_files._society_service_resolved_path(str(returned), 'fixture')
    with files.open_linked_file(raw) as stream:
        assert stream.read() == b'known-attachment'


def test_text_preview_reads_only_limit_plus_one(tmp_path, monkeypatch):
    """超大文本在读取时限流，不在全量分配之后再截断。"""
    from contextlib import contextmanager
    from management_portal.resources.workspace import files

    target = tmp_path / 'large.txt'
    target.write_bytes(b'a' * 64)
    authorize(monkeypatch, tmp_path)
    monkeypatch.setattr(workspace_domain, 'FILE_PREVIEW_MAX_BYTES', 16)
    native_open = files.open_linked_file
    reads = []

    class Reader:
        def __init__(self, file): self.file = file
        def read(self, size=-1):
            reads.append(size)
            assert 0 <= size <= 17
            return self.file.read(size)

    @contextmanager
    def traced_open(path):
        with native_open(path) as file:
            yield Reader(file) if path == target else file

    monkeypatch.setattr(files, 'open_linked_file', traced_open)
    result = workspace_domain.get_workspace_link_file(str(target), actor='fixture')
    assert reads == [17]
    assert result['truncated'] and result['content'] == 'a' * 16


@pytest.mark.parametrize('name', ['中文 #&%.PPTX', 'slides.ppt', 'report.docx', '报告.DOC', 'sheet.xlsx'])
def test_file_sources_declare_conversion_url(tmp_path, monkeypatch, name):
    from management_portal.resources.providers import folder_files
    from management_portal.resources.isa import _file_metadata

    target = tmp_path / name
    target.write_bytes(b'fixture')
    authorize(monkeypatch, tmp_path)
    local = workspace_domain.get_workspace_link_file(str(target), actor='fixture')
    address = 'workspace_0123456789ab/file/' + name.replace('%', '%25')
    resolved = folder_files.describe({'address': address, 'exists': True}, tmp_path, (name,), hide=True)
    resource = _file_metadata(resolved)
    for metadata, raw_key in [(local, 'raw_url'), (resource, 'content_url')]:
        if name.endswith('.xlsx'):
            assert metadata['preview_url'] == ''
            continue
        raw = urlsplit(metadata[raw_key])
        preview = urlsplit(metadata['preview_url'])
        assert preview.path == raw.path
        assert parse_qs(preview.query) == {**parse_qs(raw.query), 'preview': ['pdf']}
        assert not preview.fragment
        assert 'preview' not in parse_qs(raw.query)


@pytest.mark.parametrize("name,kind", [
    ("a.mjs", "text"), ("a.cpp", "text"), ("a.CJS", "text"), ("a.rs", "text"),
    ("a.ndjson", "jsonl"), ("a.jsonl", "jsonl"), ("a.mp4", "video"),
    ("a.avif", "image"), ("a.bmp", "image"), ("a.zip", "binary"),
])
def test_directory_and_link_classify_the_same_file(tmp_path, name, kind):
    from management_portal.resources.providers.folder_files import entry_kind
    target = tmp_path / name
    target.touch()
    assert entry_kind(name, target.stat()) == workspace_domain._file_kind(target) == kind


@pytest.mark.parametrize("data,limit,text,binary", [
    (b"abc\xff\n", 10, "", True), (b"abc\xe2", 4, "", True),
    (b"ab\xe2!abc", 4, "", True), (b"abc\x00", 10, "", True),
    ("ab中".encode(), 4, "ab", False), ("abc�".encode(), 6, "abc�", False),
    ("\ufeff文\r\n".encode(), 20, "\ufeff文\r\n", False), (b"", 8, "", False),
])
def test_link_and_resource_preview_share_content_and_version(tmp_path, monkeypatch, data, limit, text, binary):
    import hashlib
    from contextlib import contextmanager
    from management_portal.resources import isa, service_reads
    from management_portal.society_service.lineage import access_policy

    target = tmp_path / "note.txt"
    target.write_bytes(data)
    address = "workspace_0123456789ab/file/note.txt"
    monkeypatch.setattr(workspace_domain, "FILE_PREVIEW_MAX_BYTES", limit)
    monkeypatch.setattr(workspace_domain, "_preview_root", lambda path: tmp_path)
    monkeypatch.setattr(access_policy, "workspace_file_address", lambda path: address)
    authorization = workspace_domain._LinkFileAuthorization(tmp_path, True, "workspace")
    link = workspace_domain._workspace_link_file_payload(target, authorization)

    @contextmanager
    def reader(*args, **kwargs):
        info = dict(exists=True, filename=target.name, target_kind="file", content_size=len(data))
        yield info, None, lambda start, end: (data[start:end + 1], "text/plain", info)

    monkeypatch.setattr(service_reads, "file_summary_reader", reader)
    monkeypatch.setattr(isa, "_service", lambda: None)
    resource = isa._read_file_summary(address, "fixture", limit, meta_only=False)
    truncated = len(data) > limit
    assert link["content"] == resource["text"] == text
    assert link["binary"] == resource["binary"] == binary
    assert link["truncated"] == resource["truncated"] == truncated
    editable = not (binary or truncated)
    version = hashlib.sha256(data).hexdigest() if editable else None
    assert link.get("version") == resource.get("version") == version
    assert link["allows"]["UpdateWorkspaceFile"] == editable
    assert link["file_address"] == (address if editable else "")
