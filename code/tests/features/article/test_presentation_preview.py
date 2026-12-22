"""Office document conversion and authorized HTTP content boundaries.

:design: decision_61e50306cc79


:module: workbench.preview
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
from io import BytesIO
import asyncio
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit
import zipfile

import pytest

from management_portal.resources import office_preview as preview
from management_portal.web.http_agent_workbench import AgentWorkbenchHttp
from management_portal.features.article.http import ArticlesHttp
from management_portal.web.http_resources import ResourceHttp


def sample_pptx():
    """Two slides with text and a colored shape; no user data or external URLs."""
    output = BytesIO()
    p = 'http://schemas.openxmlformats.org/presentationml/2006/main'
    a = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    r = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
                         + ''.join(f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>' for i in (1, 2)) + '</Types>')
        archive.writestr('_rels/.rels', f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>')
        archive.writestr('ppt/presentation.xml', f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst><p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/></p:sldIdLst><p:sldSz cx="9144000" cy="5143500"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
        archive.writestr('ppt/_rels/presentation.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + ''.join(f'<Relationship Id="rId{i}" Type="{r}/slide" Target="slides/slide{i}.xml"/>' for i in (1, 2)) + '</Relationships>')
        for i, title in ((1, 'Portal Preview 中文幻灯片'), (2, 'Second slide')):
            archive.writestr(f'ppt/slides/slide{i}.xml', f'''<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}"><p:cSld><p:spTree>
<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="400000" y="400000"/><a:ext cx="8300000" cy="1200000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="DBEAFE"/></a:solidFill></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="2800"><a:latin typeface="Noto Sans"/><a:ea typeface="Noto Sans CJK SC"/></a:rPr><a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp>
</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>''')
    return output.getvalue()


@pytest.fixture
def converter(tmp_path, monkeypatch):
    from tests.support.instance_test_support import select_instance
    select_instance(monkeypatch, tmp_path / 'instance')
    monkeypatch.setattr(preview, 'libreoffice', lambda: 'fixture-soffice')
    def convert(command, **options):
        Path(options['cwd'], 'document.pdf').write_bytes(b'%PDF-1.4\nfixture')
        return SimpleNamespace(returncode=0)
    run = Mock(side_effect=convert)
    monkeypatch.setattr(preview, 'run_process', run)
    return run


@pytest.mark.parametrize('applications', ['/Applications', '/service-home/Applications'])
def test_discovers_macos_application_outside_path(tmp_path, monkeypatch, applications):
    configure_option('PORTAL_LIBREOFFICE', None)
    monkeypatch.setattr(preview.sys, 'platform', 'darwin')
    monkeypatch.setattr(preview.Path, 'home', lambda: Path('/service-home'))
    monkeypatch.setattr(preview, 'instance_runtime_root', lambda: tmp_path)
    executable = f'{applications}/LibreOffice.app/Contents/MacOS/soffice'
    monkeypatch.setattr(preview.shutil, 'which', lambda command: executable if command == executable else None)

    assert preview.libreoffice() == executable
    configure_option('PORTAL_LIBREOFFICE', '/custom/soffice')
    assert preview.libreoffice() == '/custom/soffice'


def test_busy_preview_waits_then_uses_pdf_published_by_another_worker(converter, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    waiting = Event()
    original = preview.lock_stream

    @contextmanager
    def observed(stream):
        waiting.set()
        with original(stream):
            yield

    monkeypatch.setattr(preview, 'lock_stream', observed)
    root = preview.instance_runtime_root() / "cache/presentation-preview"
    root.mkdir(parents=True, exist_ok=True)
    data = b'shared deck'
    key = preview.hashlib.sha256(b"ppt-pdf-v1\0.pptx" + data).hexdigest()
    cached = root / (key + ".pdf")
    with ThreadPoolExecutor(1) as worker:
        with (root / ".convert.lock").open("a+b") as lock, original(lock):
            result = worker.submit(preview.office_pdf, data, "waiting.pptx")
            assert waiting.wait(3)
            assert not result.done()
            cached.write_bytes(b"%PDF-fixture")
        assert result.result(3) == cached
    converter.assert_not_called()
    assert not preview._conversion_slot.locked()


def test_cache_uses_content_and_releases_conversion_slot(converter):
    first = preview.office_pdf(b'first', 'slides.pptx')
    assert preview.office_pdf(b'first', 'renamed.pptx') == first
    assert converter.call_count == 1
    assert preview.office_pdf(b'changed', 'slides.pptx') != first
    assert converter.call_count == 2
    assert not list(first.parent.glob('convert-*'))


def test_cached_pdf_does_not_require_converter(converter, monkeypatch):
    first = preview.office_pdf(b'unchanged', 'slides.pptx')
    original = first.stat()
    unavailable = Mock(side_effect=preview.OfficePreviewError('converter unavailable'))
    monkeypatch.setattr(preview, 'libreoffice', unavailable)
    for filename in ('slides.pptx', 'renamed.PPTX'):
        assert preview.office_pdf(b'unchanged', filename) == first
        assert first.read_bytes().startswith(b'%PDF-')
    unavailable.assert_not_called()
    assert converter.call_count == 1
    assert first.stat().st_mtime_ns == original.st_mtime_ns
    # A changed document or a different source format must not reuse stale PDF.
    for data, filename in ((b'changed', 'slides.pptx'), (b'unchanged', 'slides.ppt')):
        with pytest.raises(preview.OfficePreviewError, match='converter unavailable'):
            preview.office_pdf(data, filename)
    assert first.exists()
    assert not preview._conversion_slot.locked()


def test_presentation_cache_is_not_deleted_by_age(converter):
    import os
    import time
    first = preview.office_pdf(b'old', 'slides.pptx')
    old = time.time() - 8 * 86400
    os.utime(first, (old, old))
    preview.office_pdf(b'new', 'slides.pptx')
    assert first.exists()


def test_video_deck_above_64_mib_can_preview(tmp_path, converter):
    # Embedded videos can make an otherwise ordinary presentation exceed 64 MiB.
    source = tmp_path / 'deck-with-videos.pptx'
    size = 65 * 1024 * 1024
    with source.open('wb') as stream:
        stream.write(b'PK\x03\x04')
        stream.truncate(size)
    data = preview.read_office_document(source)
    assert len(data) == size
    pdf = preview.office_pdf(data, source.name)
    assert pdf.read_bytes().startswith(b'%PDF-')
    assert converter.call_count == 1
    assert source.stat().st_size == size
    with source.open('rb') as stream:
        assert stream.read(4) == b'PK\x03\x04'


@pytest.mark.parametrize(("extension", "folder"), [(".pptx", "ppt"), (".docx", "word")])
def test_office_preview_reduces_only_heavy_media_in_converter_copy(tmp_path, converter, extension, folder):
    from PIL import Image
    from management_common.process.runtime import run_process

    archive = BytesIO(sample_pptx() if extension == ".pptx" else b"")
    media = folder + "/media/"
    with zipfile.ZipFile(archive, "a") as deck:
        if extension == ".docx":
            deck.writestr("word/document.xml", "<document/>")
        for name, size in (("master.PNG", (5200, 4000)), ("logo.png", (16, 10))):
            with deck.open(media + name, "w") as output:
                with Image.new("RGBA", size, (24, 72, 144, 128)) as picture:
                    picture.save(output, "PNG")
        with Image.new("RGB", (6000, 3600), "blue") as photo:
            orientation = Image.Exif()
            orientation[274] = 6
            with deck.open(media + "photo.JPEG", "w") as output:
                photo.save(output, "JPEG", exif=orientation)
        with Image.new("RGB", (32, 16), "red") as first, Image.new("RGB", (32, 16), "blue") as last:
            with deck.open(media + "small.jpg", "w") as output:
                first.save(output, "JPEG")
            with deck.open(media + "still.gif", "w") as output:
                first.save(output, "GIF")
            for name, kind in (("demo.GIF", "GIF"), ("animation.png", "PNG")):
                with deck.open(media + name, "w") as output:
                    first.save(output, kind, save_all=True, append_images=[last])
        deck.writestr(media + "movie.mp4", b"untouched")
        deck.writestr(media + "invalid.jpg", b"unrecognized")
        deck.writestr("other/media/demo.gif", deck.read(media + "demo.GIF"))
    original = tmp_path / ("document" + extension)
    original.write_bytes(archive.getvalue())
    source = preview.read_office_document(original)
    convert = converter.side_effect

    def run(command, **kwargs):
        if command[0] != "fixture-soffice":
            return run_process(command, **kwargs)
        assert 0 < kwargs["timeout"] <= preview.CONVERSION_SECONDS
        assert command[-1].endswith(extension)
        with zipfile.ZipFile(command[-1]) as deck, zipfile.ZipFile(original) as before:
            assert deck.namelist() == before.namelist()
            changed = {media + name for name in ("master.PNG", "photo.JPEG", "demo.GIF", "animation.png")}
            for name in deck.namelist():
                if name not in changed:
                    assert deck.read(name) == before.read(name)
            with Image.open(BytesIO(deck.read(media + "master.PNG"))) as master:
                assert master.width * master.height <= 5_000_000
                assert master.width / master.height == pytest.approx(1.3, abs=0.001)
                assert master.getpixel((0, 0))[3] == 128
            with Image.open(BytesIO(deck.read(media + "photo.JPEG"))) as photo:
                assert photo.format == "JPEG" and photo.width * photo.height <= 5_000_000
                assert photo.width / photo.height == pytest.approx(5 / 3, abs=0.002)
                assert photo.getexif()[274] == 6
            for name, kind in (("demo.GIF", "GIF"), ("animation.png", "PNG")):
                with Image.open(BytesIO(deck.read(media + name))) as image:
                    assert image.format == kind and image.n_frames == 1
                    assert image.convert("RGB").getpixel((0, 0)) == (255, 0, 0)
        return convert(command, **kwargs)

    converter.side_effect = run
    pdf = preview.office_pdf(source, original.name)
    assert original.read_bytes() == source
    assert preview.office_pdf(source, "renamed" + extension) == pdf
    assert converter.call_count == 2  # one preparation, one export, no work on cache hit


def test_static_slide_removes_only_playback_metadata(tmp_path):
    from management_portal.resources.office_preview_media import prepare

    source, target = tmp_path / "deck.pptx", tmp_path / "reduced.pptx"
    head = (b'<x:sld xmlns:x="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:v="other">'
            b'<x:cSld><x:timing/></x:cSld><v:timing/><v:transition/>')
    tail = b'<x:extLst><!--keep--></x:extLst></x:sld>'
    effects = b'<x:transition/><x:timing><x:tnLst>' + b'<x:par/>' * 1000 + b'</x:tnLst></x:timing>'
    with zipfile.ZipFile(source, 'w') as deck:
        deck.writestr("ppt/slides/slide1.xml", head + effects + tail)
        deck.writestr("ppt/slides/slide2.xml", head + b"<x:timing/></x:sld>")
        deck.writestr("ppt/slides/slide3.xml", head + b"<x:timing>")
        deck.writestr("ppt/notesSlides/notesSlide1.xml", head + effects + tail)
    prepare(source, target, preview.MAX_SOURCE_BYTES)
    with zipfile.ZipFile(target) as deck:
        assert deck.read("ppt/slides/slide1.xml") == head + tail
        assert deck.read("ppt/slides/slide2.xml") == head + b"</x:sld>"
        assert deck.read("ppt/slides/slide3.xml") == head + b"<x:timing>"
        assert deck.read("ppt/notesSlides/notesSlide1.xml") == head + effects + tail


def test_failed_picture_preparation_never_supplies_partial_copy(tmp_path, converter):
    source = tmp_path / "document.pptx"
    source.write_bytes(b"original")

    def fail(command, **kwargs):
        (kwargs["cwd"] / "reduced.pptx").write_bytes(b"partial")
        return SimpleNamespace(returncode=1)

    converter.side_effect = fail
    preview._prepare_office_copy(source)
    assert source.read_bytes() == b"original"


def test_oversized_source_rejected_before_reading_or_converting(tmp_path, converter):
    source = tmp_path / 'oversized.pptx'
    with source.open('wb') as stream:
        stream.truncate(preview.MAX_SOURCE_BYTES + 1)
    with pytest.raises(preview.OfficePreviewError, match='预览上限'):
        preview.read_office_document(source)
    converter.assert_not_called()


def test_conversion_errors_limits_and_cleanup(converter, monkeypatch):
    with pytest.raises(preview.OfficePreviewError, match='PPT'):
        preview.office_pdf(b'file', 'slides.xlsx')
    monkeypatch.setattr(preview, 'MAX_SOURCE_BYTES', 4)
    with pytest.raises(preview.OfficePreviewError, match='预览上限'):
        preview.office_pdf(b'large', 'slides.ppt')
    converter.side_effect = subprocess.TimeoutExpired('soffice', 60)
    with pytest.raises(preview.OfficePreviewError, match='超时') as failure:
        preview.office_pdf(b'file', 'slides.ppt')
    from management_portal.resources.errors import resource_error_http_response
    from management_portal.web.http_errors import exception_http_error
    assert resource_error_http_response(failure.value)[0] == exception_http_error(failure.value)[0] == 504
    converter.side_effect = lambda *args, **kwargs: SimpleNamespace(returncode=1)
    with pytest.raises(preview.OfficePreviewError, match='损坏或已加密'):
        preview.office_pdf(b'file', 'slides.ppt')
    assert not preview._conversion_slot.locked()


def test_resource_preview_authorizes_each_request_and_download_stays_original(tmp_path, monkeypatch):
    handler = ResourceHttp()
    service = Mock()
    monkeypatch.setattr("management_portal.resources.get_resource_service", lambda: service)
    service.read_content.return_value = (b'original', 'application/vnd.ms-powerpoint', {'filename': 'slides.ppt'})
    pdf = tmp_path / 'cached.pdf'
    convert = Mock(return_value=pdf)
    monkeypatch.setattr(preview, 'office_pdf', convert)
    monkeypatch.setattr("management_portal.web.http_files._serve_media_file", Mock(return_value='pdf'))
    monkeypatch.setattr("management_portal.web.http_responses._serve_resource_error", lambda _request, error: error)
    url = urlsplit('/api/resources/content?address=workspace_0123456789ab/file/slides.ppt&preview=pdf')
    assert handler.content(None, url, 'viewer') == 'pdf'
    service.read_content.assert_called_once_with('workspace_0123456789ab/file/slides.ppt', actor='viewer', max_bytes=preview.MAX_SOURCE_BYTES)
    service.read_content.side_effect = PermissionError('revoked')
    assert isinstance(handler.content(None, url, 'viewer'), PermissionError)
    assert convert.call_count == 1
    original = tmp_path / 'slides.ppt'
    original.write_bytes(b'original')
    service.open_content.return_value = {'resolved_path': str(original)}
    download = Mock(return_value="original")
    monkeypatch.setattr("management_portal.web.http_files._serve_download_file", download)
    assert handler.content(None, urlsplit(url.geturl() + '&download=1'), 'viewer') == 'original'
    download.assert_called_once_with(None, original)


@pytest.mark.parametrize('suffix', ['.ppt', '.pptx', '.doc', '.DOCX'])
def test_article_preview_authorizes_caches_and_preserves_original(tmp_path, monkeypatch, converter, suffix):
    from management_portal.features.article import registry as article_registry, files as article_files
    article_id = 'article_0123456789ab'
    root = tmp_path / 'article'
    root.mkdir()
    source = root / ('幻灯片' + suffix)
    source.write_bytes(b'original presentation')
    monkeypatch.setattr(article_registry, '_article_source_context', lambda _id: ({}, {}, root))
    handler = ArticlesHttp.__new__(ArticlesHttp)
    handler.session_actor = lambda _request: 'viewer'
    handler.require_resource = Mock()
    handler.respond = lambda _request, status, data: (status, data)
    handler.exception_response = lambda _request, error: (403, str(error))
    handler.serve_media = lambda _request, path, media: (path, media)
    handler.serve_download = lambda _request, path: ('download', path)
    handler.media_content_type = lambda _path: 'application/vnd.ms-powerpoint'
    params = {'article_id': article_id, 'action': 'raw'}
    metadata = article_files.describe_article_file(article_id, source.name)
    url = metadata['preview_url']
    assert url == metadata['rawUrl'] + '&preview=pdf'
    read = lambda target=url: handler.workspace_read(None, urlsplit(target), 'ignored', params)
    pdf, media = read()
    assert media == 'application/pdf' and pdf.read_bytes().startswith(b'%PDF-')
    assert pdf != source and source.read_bytes() == b'original presentation'
    assert read() == (pdf, media)
    assert converter.call_count == 1
    assert handler.require_resource.call_args_list == [((article_id, 'viewer'),)] * 2
    assert read(url + '&download=1') == ('download', source)
    assert read(metadata['downloadUrl']) == ('download', source)
    assert read(metadata['rawUrl']) == (source, 'application/vnd.ms-powerpoint')
    assert converter.call_count == 1
    # Authorization runs even with a ready PDF; revoked users never reach the cache.
    handler.require_resource.side_effect = PermissionError('revoked')
    assert read()[0] == 403
    assert converter.call_count == 1
    handler.require_resource.side_effect = None
    # The existing Article resolver still rejects traversal and symlink escapes.
    outside = tmp_path / ('outside' + suffix)
    outside.write_bytes(b'outside')
    (root / ('escape' + suffix)).symlink_to(outside)
    for relative in ('../' + outside.name, 'escape' + suffix):
        assert read(f'/api/articles/{article_id}/raw?path={relative}&preview=pdf')[0] == 400
    assert read(f'/api/articles/{article_id}/raw?path=missing.ppt&preview=pdf')[0] == 404
    assert converter.call_count == 1
    source.write_bytes(b'changed presentation')
    assert read()[0] != pdf
    assert converter.call_count == 2
    source.write_bytes(b'broken presentation')
    converter.side_effect = lambda *a, **kw: SimpleNamespace(returncode=1)
    status, error = read()
    assert status == 400 and '损坏或已加密' in error['error']
    assert read(metadata['downloadUrl']) == ('download', source)


@pytest.mark.parametrize('filename', ['slides.pptx', '报告.docx', 'report.doc'])
def test_local_file_permission_checked_before_conversion(tmp_path, monkeypatch, filename):
    handler = AgentWorkbenchHttp()
    api = Mock()
    monkeypatch.setattr("management_portal.web.web_clients.workspace_api", api)
    monkeypatch.setattr("management_portal.web.http_files._society_service_resolved_path", lambda value, _description: Path(value))
    monkeypatch.setattr("management_portal.web.http_responses._serve_link_file_permission_denied", lambda request: 'denied')
    monkeypatch.setattr("management_portal.web.http_responses._serve_agent_workbench_error", lambda request, error: error)
    download = Mock(return_value='original')
    monkeypatch.setattr("management_portal.web.http_files._serve_linked_file", download)
    monkeypatch.setattr("management_portal.web.http_files._serve_media_file", Mock(return_value='pdf'))
    original = tmp_path / filename
    original.write_bytes(b'original')
    api.resolve_workspace_link_file_path.return_value = original
    convert = Mock(return_value=tmp_path / 'preview.pdf')
    monkeypatch.setattr(preview, 'office_pdf', convert)
    url = urlsplit('/api/agent-workbench/link-file-raw?path=/' + filename + '&preview=pdf')
    assert handler.get_link_file_raw(None, url, 'viewer') == 'pdf'
    api.resolve_workspace_link_file_path.assert_called_once_with('/' + filename, allow_outside_roots=False, actor='viewer')
    assert handler.get_link_file_raw(None, urlsplit(url.geturl() + '&download=1'), 'viewer') == 'original'
    download.assert_called_once_with(None, original, download=True)
    api.resolve_workspace_link_file_path.side_effect = PermissionError('denied')
    assert handler.get_link_file_raw(None, url, 'viewer') == 'denied'
    assert convert.call_count == 1


@pytest.mark.parametrize('filename', ['presentation.pptx', '报告.docx', 'report.doc'])
def test_upload_preview_uses_authenticated_metadata(tmp_path, monkeypatch, filename):
    from management_portal.web import asgi
    from management_portal import resources
    from starlette.requests import Request
    source = tmp_path / filename
    source.write_bytes(b'original')
    meta = {'filename': source.name, 'content_size': 8, 'content_mtime_ns': 10,
            'media_type': 'application/octet-stream', 'target_kind': 'file'}
    read = Mock(return_value=(b'original', meta['media_type'], meta))
    service = SimpleNamespace(resolve=Mock(return_value=meta), read_content=read, read_content_range=read)
    monkeypatch.setattr(resources, 'get_resource_service', lambda: service)
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('viewer', 'web'))
    convert = Mock(return_value=tmp_path / 'result.pdf')
    monkeypatch.setattr(preview, 'office_pdf', convert)
    scope = {'type': 'http', 'method': 'GET', 'scheme': 'http', 'path': '/api/uploads/upload_0123456789abcdef01234567',
             'headers': [], 'query_string': b'preview=pdf', 'server': ('testserver', 80),
             'path_params': {'upload_id': 'upload_0123456789abcdef01234567'}}
    request = Request(scope)
    response = asyncio.run(asgi.upload_content(request))
    assert response.status_code == 200
    assert response.media_type == 'application/pdf'
    convert.assert_called_once_with(b'original', filename)
    async def download():
        response = await asgi.upload_content(Request({**scope, 'query_string': b'preview=pdf&download=1'}))
        return b''.join([part async for part in response.body_iterator])
    assert asyncio.run(download()) == b'original'
    monkeypatch.setattr(asgi, '_instruction_principal', lambda request: ('', 'web'))
    assert asyncio.run(asgi.upload_content(request)).status_code == 401
    assert read.call_count == 2


@pytest.mark.skipif(os.environ.get('PORTAL_TEST_PRESENTATIONS') != '1', reason='requires LibreOffice and Poppler')
def test_real_pptx_and_legacy_ppt(tmp_path, monkeypatch):
    if executable := os.environ.get('PORTAL_LIBREOFFICE'):
        configure_option('PORTAL_LIBREOFFICE', executable)
    executable = preview.libreoffice()
    from tests.support.instance_test_support import select_instance
    select_instance(monkeypatch, tmp_path / 'instance')
    monkeypatch.setattr(preview, 'libreoffice', lambda: executable)
    convert = Mock(wraps=preview.run_process)
    monkeypatch.setattr(preview, 'run_process', convert)
    data = sample_pptx()
    source = tmp_path / 'slides.pptx'
    source.write_bytes(data)
    pdf = preview.office_pdf(data, source.name)
    assert b'Pages:           2' in subprocess.check_output(['pdfinfo', str(pdf)])
    text = subprocess.check_output(['pdftotext', str(pdf), '-']).decode()
    assert 'Portal Preview' in text and '中文幻灯片' in text and 'Second slide' in text
    before = pdf.stat().st_mtime_ns
    assert preview.office_pdf(data, 'renamed.pptx') == pdf
    assert pdf.stat().st_mtime_ns == before
    assert sum(call.args[0][0] == executable for call in convert.call_args_list) == 1
    preview.run_process([executable, '-env:UserInstallation=' + (tmp_path / 'export-profile').as_uri(),
                         '--headless', '--convert-to', 'ppt:MS PowerPoint 97', '--outdir', str(tmp_path), str(source)],
                        capture_output=True, timeout=60, check=True)
    legacy = preview.office_pdf(source.with_suffix('.ppt').read_bytes(), 'slides.ppt')
    assert b'Pages:           2' in subprocess.check_output(['pdfinfo', str(legacy)])
    assert 'Second slide' in subprocess.check_output(['pdftotext', str(legacy), '-']).decode()
    calls = convert.call_count
    assert preview.office_pdf(source.with_suffix('.ppt').read_bytes(), 'renamed.ppt') == legacy
    assert convert.call_count == calls


@pytest.mark.skipif(os.environ.get('PORTAL_TEST_PRESENTATIONS') != '1', reason='requires LibreOffice and Poppler')
def test_real_docx_and_legacy_doc_preview_and_download(tmp_path, monkeypatch):
    """Actual Word layout survives conversion and the shared/Article PDF viewers."""
    if executable := os.environ.get('PORTAL_LIBREOFFICE'):
        configure_option('PORTAL_LIBREOFFICE', executable)
    executable = preview.libreoffice()
    from tests.support.instance_test_support import select_instance
    select_instance(monkeypatch, tmp_path / 'instance')
    monkeypatch.setattr(preview, 'libreoffice', lambda: executable)
    source = tmp_path / '报告.docx'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('[Content_Types].xml', '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>''')
        archive.writestr('_rels/.rels', '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>''')
        archive.writestr('word/document.xml', '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:r><w:rPr><w:b/><w:rFonts w:ascii="Noto Sans" w:eastAsia="Noto Sans CJK SC"/></w:rPr><w:t>Word Preview 中文文档</w:t></w:r></w:p>
<w:tbl><w:tblPr><w:tblW w:w="6000" w:type="dxa"/></w:tblPr><w:tblGrid><w:gridCol w:w="3000"/><w:gridCol w:w="3000"/></w:tblGrid>
<w:tr><w:tc><w:p><w:r><w:t>Table cell A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Table cell B</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:r><w:br w:type="page"/></w:r></w:p><w:p><w:r><w:t>Second Word page</w:t></w:r></w:p>
<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>
</w:body></w:document>''')
    original = source.read_bytes()
    pdf = preview.office_pdf(original, source.name)
    assert b'Pages:           2' in subprocess.check_output(['pdfinfo', str(pdf)])
    text = subprocess.check_output(['pdftotext', str(pdf), '-']).decode()
    for expected in ('Word Preview', '中文文档', 'Table cell A', 'Table cell B', 'Second Word page'):
        assert expected in text
    assert source.read_bytes() == original
    assert preview.office_pdf(original, 'renamed.DOCX') == pdf
    preview.run_process([executable, '-env:UserInstallation=' + (tmp_path / 'export-profile').as_uri(),
                         '--headless', '--convert-to', 'doc:MS Word 97', '--outdir', str(tmp_path), str(source)],
                        capture_output=True, timeout=60, check=True)
    legacy = preview.office_pdf(source.with_suffix('.doc').read_bytes(), '报告.doc')
    assert b'Pages:           2' in subprocess.check_output(['pdfinfo', str(legacy)])
    assert 'Second Word page' in subprocess.check_output(['pdftotext', str(legacy), '-']).decode()
    for mode in ([], ['--article']):
        result = subprocess.run(
            ['node', str(Path(__file__).resolve().parents[2] / "core/javascript/presentation_preview.browser.cjs"),
             str(pdf), '2', 'Word Preview', 'Second Word page', '--word', '--original', str(source), *mode],
            capture_output=True, text=True, timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('script', ['presentation_preview.cjs', 'presentation_preview_sources.cjs'])
def test_browser_contract(script):
    subprocess.run(['node', str(Path(__file__).resolve().parents[2] / "core/javascript" / script)], check=True, timeout=30)


@pytest.mark.parametrize('mode', [[], ['--article']], ids=['shared-preview', 'article-file'])
def test_chromium_renders_converted_pdf_pages_zoom_and_original_download(mode):
    """共享 Preview 在 Chromium 中逐页渲染演示文稿转换出的 PDF，可缩放且下载原文件

    用两页 PDF 夹具代替 LibreOffice 输出，经支持 Range 的本地内容路由读取；核对页数、首尾页文字、滚动渲染、放大和原 slides.pptx 下载。

    :module: workbench.preview
    """
    pdf = Path(__file__).resolve().parents[2] / 'fixtures/paper-synthetic-counts.pdf'
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[2] / "core/javascript/presentation_preview.browser.cjs"),
         str(pdf), '2', 'Synthetic Counts Study', 'TAU SYNTHETIC SAMPLE - continued', *mode],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
