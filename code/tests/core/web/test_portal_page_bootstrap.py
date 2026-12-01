"""
:module: platform.core
"""
from tests.support.runtime_configuration_support import configure_runtime
from tests.support.security_http_support import session_headers, session_resolver
import json
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

from management_portal.web import http_auth, script_groups
from management_portal.web.page_bootstrap import inject_page_bootstrap


TRANSLATION_SCRIPTS = ("/static/portal_translation_manifest.js", "/static/portal_translation_loader.js")


def authenticated_request():
    request = SimpleNamespace(headers=session_headers())
    http_auth.bind_request_identity(request, session_resolver("playwright"))
    return request


def versioned(source):
    path = Path(__file__).resolve().parents[3] / 'management_portal' / source.lstrip('/')
    return source + '?portal_v=sha256-' + hashlib.sha256(path.read_bytes()).hexdigest()


def test_bootstrap_precedes_resources_and_preserves_versioned_manifest():
    """页面启动脚本插在所有资源之前，清单保留带版本号的资源并去重，重复注入无变化"""
    document = b'''<!doctype html><html><head>
      <script src="/static/portal_theme.js?portal_v=123"></script>
      <link rel="stylesheet" href="/static/portal.css?portal_v=456">
      <script src="/static/app.js"></script><script src="/static/app.js"></script>
      <link rel="preload" href="/static/optional.js" as="script">
      </head><body><header data-portal-site-header></header>
      <main id="workbench" data-portal-boot-required="Workbench"></main>
      <img src="/static/example.png"></body></html>'''
    result = inject_page_bootstrap(document).decode()
    assert result.index('id="portalPageBootScript"') < result.index('src="/static/portal_theme.js')
    config = json.loads(re.search(r'\}\s*\)\((\{.*?\})\);</script>', result).group(1))
    assert config == {
        "assets": ["/static/portal_theme.js?portal_v=123", "/static/portal.css?portal_v=456", "/static/app.js"],
        "navigation": True,
        "checks": [{"id": "workbench", "label": "Workbench"}],
    }
    assert inject_page_bootstrap(result.encode()) == result.encode()


def test_bootstrap_escapes_manifest_and_does_not_instrument_unrelated_html():
    """页面启动脚本转义清单中的 script 结束符，不注入与 Portal 无关的 HTML"""
    document = b'''<html><head><script src="/static/portal_theme.js"></script></head>
      <body><div id="root" data-portal-boot-required="&lt;/script&gt;broken"></div></body></html>'''
    result = inject_page_bootstrap(document)
    assert b'\\u003c/script>' in result
    assert result.count(b'</script>') == 2
    for plain in (b'<html><head></head><body>Preview</body></html>',
                  b'<head><script src="/static/portal_theme.js"></script></head><body>Login</body>'):
        assert inject_page_bootstrap(plain) == plain


def test_declared_eager_workbenches_are_included_in_manifest(monkeypatch):
    """Lineage、论文和文章页声明的工作台根节点列入启动检查清单"""
    from management_portal.web import http_auth, http_documents, http_responses

    monkeypatch.setattr(http_auth, '_get_request_actor', lambda handler: '')
    monkeypatch.setattr(http_responses, '_serve_payload',
                        lambda handler, status, data, content_type, **options: data.decode())
    root = Path(__file__).resolve().parents[3] / 'management_portal'
    for route, name, host in (
        ('/lineage', 'web/templates/lineage.html', 'lineageWorkbenchRoot'),
        ('/paper', 'features/paper/templates/paper.html', 'paperWorkbench'),
        ('/article', 'features/article/templates/article_workspace.html', 'articleWorkspaceGrid'),
    ):
        result = http_documents._serve_bytes(
            SimpleNamespace(path=route), 200, (root / name).read_bytes(), 'text/html')
        script = result.split('<script id="portalPageBootScript">', 1)[1].split('</script>', 1)[0]
        config = json.loads(script.rsplit(')(', 1)[1][:-2])
        assert {check['id'] for check in config['checks']} == {host}
        assert config['navigation'] is True


def test_html_response_injects_after_versioning_without_changing_identity_or_cache_policy(monkeypatch):
    """HTML 响应在资源加版本号后注入启动脚本，身份引导顺序和缓存策略不变"""
    from management_portal.web import http_documents, http_responses, user_preferences

    configure_runtime(build_id='boot-contract')
    request = authenticated_request()
    monkeypatch.setattr(user_preferences, "_portal_user_preferences", lambda username: {})
    monkeypatch.setattr(http_responses, "_serve_payload", lambda *args, **kwargs: (args, kwargs))
    html = b'''<html><head><script src="/static/portal_theme.js"></script>
      <script src="/static/portal_identity.js"></script></head>
      <body><header data-portal-site-header></header></body></html>'''
    args, options = http_documents._serve_bytes(request, 200, html, "text/html", cache_control="private, no-cache")
    result = args[2].decode()
    config = json.loads(re.search(r'\}\s*\)\((\{.*?\})\);</script>', result).group(1))
    assert config["assets"] == [versioned(source) for source in (*TRANSLATION_SCRIPTS, "/static/portal_theme.js", "/static/portal_identity.js")]
    assert result.index('id="portalPageBootScript"') < result.index('__PORTAL_IDENTITY_BOOTSTRAP__')
    assert result.index('__PORTAL_IDENTITY_BOOTSTRAP__') < result.index('src="/static/portal_identity.js')
    assert options["cache_control"] == "private, no-cache"
    args, _ = http_documents._serve_bytes(request, 200, b'{}', "application/json")
    assert args[2] == b'{}'


def test_html_response_expands_script_groups_before_versioning(monkeypatch):
    """HTML 响应先展开页面写的脚本组，组内脚本与其他脚本一样带版本号并列入启动清单"""
    from management_portal.web import http_documents, http_responses, user_preferences

    configure_runtime(build_id='group-contract')
    request = authenticated_request()
    monkeypatch.setattr(user_preferences, "_portal_user_preferences", lambda username: {})
    monkeypatch.setattr(http_responses, "_serve_payload", lambda *args, **kwargs: (args, kwargs))
    html = b'''<html><head><script src="/static/portal_theme.js"></script>
      <script data-portal-script-group="chat-workspace"></script></head>
      <body><header data-portal-site-header></header></body></html>'''
    args, _ = http_documents._serve_bytes(request, 200, html, "text/html")
    result = args[2].decode()
    config = json.loads(re.search(r'\}\s*\)\((\{.*?\})\);</script>', result).group(1))
    assert config["assets"] == [versioned(source) for source in (
        *TRANSLATION_SCRIPTS, "/static/portal_theme.js", *script_groups.scripts("chat-workspace"))]
    assert "data-portal-script-group" not in result


def test_article_first_paint_uses_authenticated_appearance_before_page_module():
    """Article and the shared theme start from the same request's appearance."""
    from management_portal.web import http_documents, http_responses, user_preferences

    from unittest.mock import patch

    appearance = {"motion": "reduced", "auto_colors": {"accent": "#733399", "bubble_intensity": 64}}
    reads = []
    def preferences(username):
        reads.append(username)
        return {"appearance": appearance, "last_resident_creation": {"private": "excluded-marker"}}

    template = Path(__file__).resolve().parents[3] / "management_portal/features/article/templates/article_workspace.html"
    with patch.object(user_preferences, "_portal_user_preferences", preferences), patch.object(
        http_responses, "_serve_payload", side_effect=lambda handler, status, data, *args, **kwargs: data
    ):
        document = http_documents._serve_bytes(authenticated_request(), 200, template.read_bytes(), "text/html")
    initial = re.search(rb'__PORTAL_INITIAL_APPEARANCE__=(.*?);</script>', document)
    assert json.loads(initial[1]) == appearance
    assert reads == ["playwright"]
    assert b"excluded-marker" not in document
    assert b'data-portal-navigation blocking="render" src="/static/article_workspace_page.mjs?' in document
    assert document.index(b'data-portal-first-paint') < document.index(b'</head>')
