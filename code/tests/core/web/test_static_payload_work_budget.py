"""Static representations share source reads and avoid unused encodings.

:module: platform.core
:design: decision_f25266e5a0e7
:importance: P1
"""
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
from pathlib import Path
import threading

import pytest

from management_portal.web import http_static_files as static
from tests.support.portal_response_delivery_test_support import _ResponseHarness


@pytest.fixture
def asset(tmp_path):
    path = tmp_path / 'app.js'
    path.write_bytes(b'const application = "stable";\n' * 1000)
    return path


def serve(path, version='', tag=''):
    request = _ResponseHarness()
    request.path = '/static/app.js' + ('?portal_v=' + version if version else '')
    request.headers['If-None-Match'] = tag
    static._serve_static_file(request, path, 'application/javascript')
    return request


def test_document_and_concurrent_encodings_share_one_source_read(asset, monkeypatch):
    original_read = Path.read_bytes
    reads = []
    lock = threading.Lock()

    def read(path):
        if path == asset:
            with lock:
                reads.append(path)
        return original_read(path)

    monkeypatch.setattr(Path, 'read_bytes', read)
    variants = [False, True] * 8
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda zipped: static._cached_static_payload(asset, gzip_variant=zipped), variants))
    expected = original_read(asset)
    for zipped, (data, encoding, version) in zip(variants, results):
        assert (gzip.decompress(data) if zipped else data) == expected
        assert encoding == ('gzip' if zipped else '')
        assert version == 'sha256-' + hashlib.sha256(expected).hexdigest()
    assert len(reads) == 1


def test_slow_failed_source_does_not_block_other_assets_or_poison_retry(asset, monkeypatch):
    started, release = threading.Event(), threading.Event()
    other = asset.with_name("other.js")
    other.write_bytes(b"independent")
    original = Path.read_bytes

    def read(path):
        if path == asset and not started.is_set():
            started.set()
            assert release.wait(5)
            raise OSError("source temporarily unavailable")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(static._cached_static_payload, asset, gzip_variant=False)
        try:
            assert started.wait(2)
            fast = pool.submit(static._cached_static_payload, other, gzip_variant=False)
            assert fast.result(timeout=2)[0] == b"independent"
        finally:
            release.set()
        with pytest.raises(OSError, match="temporarily unavailable"):
            slow.result()
    assert static._cached_static_payload(asset, gzip_variant=False)[0] == original(asset)


def test_gzip_revalidation_skips_compression_and_200_reuses_encoding(asset, monkeypatch):
    original = asset.read_bytes()
    version = 'sha256-' + hashlib.sha256(original).hexdigest()
    calls = []
    compress = gzip.compress

    def encode(data, **kwargs):
        calls.append(data)
        return compress(data, **kwargs)

    monkeypatch.setattr(static.gzip, 'compress', encode)
    tag = '"' + version + '-gzip"'
    cached = serve(asset, version, 'W/' + tag)
    assert cached.status == 304 and cached.wfile.getvalue() == b''
    assert calls == []
    for _ in range(2):
        response = serve(asset, version)
        assert response.status == 200
        assert response.response_headers['ETag'] == tag
        assert gzip.decompress(response.wfile.getvalue()) == original
    assert calls == [original]
    asset.write_bytes(original.replace(b'stable', b'latest'))
    rejected = serve(asset, version, tag)
    assert rejected.status == 409 and rejected.response_headers['Cache-Control'] == 'no-store'
    assert calls == [original]
