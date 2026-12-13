"""Release HTML reads the installed artifact once, without binding a user.

:module: platform.core
:design: decision_f25266e5a0e7
:importance: P1
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from types import SimpleNamespace

from management_portal.web import frontend_assets, frontend_publication as delivery
from management_portal.web import http_auth, http_portal_pages, http_responses, http_static_files
from management_portal.web import user_preferences
from scripts.build_portal_module_graph import output


def test_release_first_document_uses_only_one_publication_probe(monkeypatch):
    """首个请求就命中启动准备的静态信息。两个访问者不共享身份或偏好。"""
    root = frontend_assets.ROOT
    monkeypatch.setattr(delivery, '_release', delivery.Publications(root))
    publication = delivery._release.current()
    probes = []
    original = os.stat

    def probe(path, *args, **kw):
        if isinstance(path, (str, Path)) and Path(path).is_relative_to(root):
            probes.append(Path(path))
        return original(path, *args, **kw)

    def unexpected(*args, **kwargs):
        raise AssertionError('Release must not discover files or compute dependencies per page')

    monkeypatch.setattr(http_auth, '_get_request_actor', lambda handler: handler.actor)
    monkeypatch.setattr(user_preferences, '_portal_user_preferences',
                        lambda name: {'appearance': {'language': 'en' if name == 'alice' else 'zh-CN'}})
    monkeypatch.setattr(http_responses, '_serve_payload', lambda *args, **kwargs: args[2])
    monkeypatch.setattr(http_static_files, '_document_plan', unexpected)
    monkeypatch.setattr(frontend_assets, '_existing', unexpected)
    monkeypatch.setattr(Path, 'read_bytes', unexpected)
    monkeypatch.setattr(os, 'stat', probe)
    for route in (http_portal_pages.lineage, http_portal_pages.home, http_portal_pages.workbenches):
        for actor, other, language in [('alice', 'bob', 'en'), ('bob', 'alice', 'zh-CN')]:
            probes.clear()
            with delivery.request():
                request = SimpleNamespace(path='/' + route.__name__, actor=actor)
                result = route(request, None, actor).decode()
            assert f'"username":"{actor}"' in result
            assert f'"username":"{other}"' not in result
            assert f'__PORTAL_LANGUAGE__="{language}"' in result
            assert 'portalStaticAssetVersions' in result
            assert probes == [root / 'web/module_graph.json']
    assert publication.plan.cache_info().hits >= 6


def test_publish_during_request_keeps_old_page_and_switches_next_request(tmp_path, monkeypatch):
    """切换时模板和依赖同批生效，在途读者仍用同一份清单。"""
    assets = tmp_path / 'static'
    templates = tmp_path / 'web/templates'
    assets.mkdir()
    templates.mkdir(parents=True)
    script = assets / 'entry.mjs'
    page = templates / 'fixture.html'

    def build(label):
        page.write_text(f'<head><script type="module" src="/static/entry.mjs"></script></head>{label}')
        script.write_text(f'import "./{label}.mjs";')
        (assets / f'{label}.mjs').write_text('export const loaded = true;')
        manifest, data = output(tmp_path, {})
        staged = manifest.with_suffix('.tmp')
        staged.write_bytes(data)
        staged.replace(manifest)

    build('first')
    monkeypatch.setattr(delivery, '_release', delivery.Publications(tmp_path))

    def read():
        with delivery.request():
            return http_static_files._version_static_asset_urls(frontend_assets.template('fixture.html'))

    with delivery.request():
        first = read()
        in_progress = frontend_assets.template('fixture.html')
        build('second')
        with ThreadPoolExecutor(max_workers=4) as pool:
            following = list(pool.map(lambda _: read(), range(8)))
        assert http_static_files._version_static_asset_urls(in_progress) == first
    assert first.endswith(b'first') and b'first.mjs?portal_v=' in first and b'second.mjs' not in first
    assert all(x.endswith(b'second') and b'second.mjs?portal_v=' in x and b'first.mjs' not in x for x in following)
    outside = tmp_path / 'outside.js'
    outside.write_text('must not be served')
    script.unlink()
    script.symlink_to(outside)
    with delivery.request():
        assert http_static_files._static_fallback_file('/static/entry.mjs') is None


def test_published_file_checks_only_indexed_components_and_rejects_redirects(tmp_path, monkeypatch):
    from pathlib import Path
    from management_portal.web.frontend_assets import published_file

    owner = tmp_path / 'features/example/static'
    folder = owner / 'icons'
    folder.mkdir(parents=True)
    name = 'icons/icon.svg'
    relative = 'features/example/static/' + name
    target = owner / name
    target.write_text('icon')
    probes = []
    lstat = Path.lstat
    with monkeypatch.context() as scope:
        scope.setattr(Path, 'lstat', lambda path: probes.append(path) or lstat(path))
        assert published_file(tmp_path, relative, name) == target
        assert len(probes) == 5 and all(p.is_relative_to(tmp_path) for p in probes)
    assert published_file(tmp_path, 'static/../secret', '../secret') is None
    folder.rename(owner / 'local')
    folder.symlink_to(owner / 'local')
    assert published_file(tmp_path, relative, name) == owner / 'local/icon.svg'
    folder.unlink()
    (tmp_path / 'icon.svg').write_text('private')
    folder.symlink_to(tmp_path)
    assert published_file(tmp_path, relative, name) is None
    owner.rename(tmp_path / 'moved')
    owner.symlink_to(tmp_path / 'moved')
    assert published_file(tmp_path, relative, name) is None


def test_published_code_and_styles_serve_the_same_bytes_without_disk_or_hash(monkeypatch):
    """发布快照直接提供页面样式和脚本，按原编码、缓存和失效协议响应。"""
    import hashlib
    import gzip
    from urllib.parse import urlsplit
    from tests.support.portal_response_delivery_test_support import _ResponseHarness

    root = frontend_assets.ROOT
    monkeypatch.setattr(delivery, '_release', delivery.Publications(root))
    publication = delivery._release.current()
    pages = [publication.templates[publication.pages[item]] for item in ('lineage.html', 'login.html')]
    for data in pages:
        assert b'/static/portal_components.bundle.css' in data
        assert b'/static/portal_components_conversation.css' in data
        assert b'/static/portal_components_queue.css' not in data
    assert b'/static/hatg_panel.bundle.css' in pages[0]
    def unexpected(*args):
        raise AssertionError('static publication fell through to file lookup or digest calculation')
    urls = ['portal_components.bundle.css', 'hatg_panel.bundle.css', 'portal_identity.js', 'lineage_workbench.mjs']
    for name in urls:
        filename = 'static/' + name
        body = publication.inline[filename]
        version = 'sha256-' + hashlib.sha256(body).hexdigest()
        url = '/' + filename + '?portal_v=' + version
        with monkeypatch.context() as scope, delivery.request():
            scope.setattr(http_static_files, '_static_fallback_file', unexpected)
            scope.setattr(http_static_files, 'hashlib', SimpleNamespace(sha256=unexpected))
            def serve(address, tag=''):
                req = _ResponseHarness()
                req.path = address
                req.headers['If-None-Match'] = tag
                http_static_files._route_static(req, urlsplit(address), http_static_files._public_content_type)
                return req
            first = serve(url)
            data = first.wfile.getvalue()
            if first.response_headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
            assert first.status == 200 and data == body
            assert serve(url, first.response_headers['ETag']).status == 304
            assert serve(url + 'old').status == 409


def test_api_and_release_bypass_without_page_reads(monkeypatch):
    """未触及页面和静态文件的请求不应读取发布清单。"""
    monkeypatch.setattr(delivery, '_release', delivery.Publications(Path('no-such-release')))
    with delivery.request():
        pass
    assert frontend_assets.current_publication() is None
