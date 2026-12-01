"""Classic hosts project the same Chat graph used by native module hosts.

:module: platform.core
"""

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from management_portal.web import script_groups


ROOT = Path(__file__).resolve().parents[3]
ENTRY = "/static/portal_chat_workspace.js"
CHAT_SCRIPT = re.compile(r"/static/(?:chat_workspace_[a-z_]+|portal_chat_workspace|portal_display_protocol|portal_ui_primitives|portal_instruction_client)\.js")
GROUP = script_groups.scripts("chat-workspace")


class ScriptParser(HTMLParser):
    """Script sources in document order, with their loading attributes. A
    native view lists its scripts in a JSON block, which is read in place."""

    def __init__(self):
        super().__init__()
        self.scripts = []
        self._json = None

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        attributes = dict(attrs)
        if attributes.get("src"):
            self.scripts.append((attributes["src"].partition("?")[0], "defer" in attributes, "async" in attributes))
        self._json = [] if attributes.get("type") == "application/json" else None

    def handle_data(self, data):
        if self._json is not None:
            self._json.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._json is not None:
            listed = json.loads("".join(self._json))
            if isinstance(listed, dict):
                self.scripts.extend((source, False, False) for source in listed.get("scripts", []))
            self._json = None


def chat_scripts(text):
    parser = ScriptParser()
    parser.feed(text)
    return [script for script in parser.scripts if CHAT_SCRIPT.fullmatch(script[0])]


PORTAL = ROOT / "management_portal"
HOME = PORTAL / "web/templates/index.html"
PAGES = sorted({*PORTAL.glob("web/templates/*.html"), *PORTAL.glob("features/*/page/*.html")})
HOSTS = [HOME, *(path for path in PAGES if path != HOME and '"chat-workspace"' in path.read_text(encoding="utf-8"))]
IDS = [str(path.relative_to(ROOT)) for path in HOSTS]


def test_chat_group_lists_every_module_once_before_the_entry_script():
    """chat-workspace 脚本组列出全部 Chat 模块各一次，入口脚本 portal_chat_workspace.js 排在最后。

    :module: workbench.chat
    """
    modules = {f"/static/{path.name}" for path in (ROOT / "management_portal/static").glob("chat_workspace_*.js")}
    assert GROUP[-1] == ENTRY
    assert len(set(GROUP)) == len(GROUP)
    assert set(GROUP[:-1]) == modules | {
        "/static/portal_display_protocol.js", "/static/portal_ui_primitives.js", "/static/portal_instruction_client.js",
    }

@pytest.mark.parametrize("path", HOSTS, ids=IDS)
def test_expanded_hosts_load_the_chat_group_in_order_like_its_placeholder(path):
    """页面展开后按脚本组的顺序加载对话工作区的全部脚本，加载方式与占位元素相同。

    :module: workbench.chat
    """
    text = path.read_text(encoding="utf-8")
    expanded = script_groups.expand_document(text)
    scripts = chat_scripts(expanded)
    placeholder = re.search(r'<script\b[^>]*data-portal-script-group="chat-workspace"[^>]*>', text)
    if placeholder and 'type="module"' in placeholder[0]:
        entry = script_groups.entrypoint("chat-workspace")
        assert expanded.count(f'<script type="module" src="/static/{entry}"></script>') == 1
        assert not scripts
        return
    sources = [source for source, *_ in scripts]
    preloaded = [source for source, *_ in chat_scripts(text.split('data-portal-script-group="chat-workspace"', 1)[0])]
    assert sources == [*preloaded, *(source for source in GROUP if source not in preloaded)]
    loading = (bool(placeholder and " defer" in placeholder[0]), False)
    assert all(tuple(script[1:]) == loading for script in scripts)


def test_expansion_keeps_the_rest_of_a_document():
    """展开只替换占位元素和资源清单中的脚本组，其余内容与缩进保持不变。

    :module: workbench.chat
    """
    text = ('<head>\n    <script src="/static/a.js"></script>\n'
            '    <script defer data-portal-script-group="chat-workspace"></script>\n'
            '<script type="application/json" id="xNativeViewAssets">'
            '{"styles": ["/static/x.css"], "scripts": ["/static/a.js", {"script-group": "chat-workspace"}, "/static/x.js"]}'
            '</script>\n</head>')
    expanded = script_groups.expand_document(text)
    lines = expanded.splitlines()
    assert lines[1] == '    <script src="/static/a.js"></script>'
    assert lines[2:2 + len(GROUP)] == [f'    <script defer src="{source}"></script>' for source in GROUP]
    assets = json.loads(re.search(r'id="xNativeViewAssets">(.*?)</script>', expanded, re.S)[1])
    assert assets == {"styles": ["/static/x.css"], "scripts": ["/static/a.js", *GROUP, "/static/x.js"]}
    assert script_groups.expand_document("<p>no groups</p>") == "<p>no groups</p>"


def test_unknown_group_is_an_error():
    """页面写了不存在的脚本组时展开报错，不静默丢掉脚本。

    :module: workbench.chat
    """
    with pytest.raises(KeyError, match="no script group 'missing'"):
        script_groups.expand_document('<script data-portal-script-group="missing"></script>')


def test_server_serves_every_script_of_the_group_publicly():
    """服务端的公开静态文件列表包含脚本组中的每个脚本。

    :module: workbench.chat
    """
    from management_portal.web import serve_management_portal as portal

    public = {route.path for route in portal._portal_route_definitions()
              if route.method == "GET" and route.phase == "public" and route.match == "exact"}
    assert set(GROUP) <= public


def test_module_entry_uses_existing_authenticated_static_route(monkeypatch):
    """私有页面加载模块经原有认证静态路由，既有公开 .js 地址照常登记。"""
    from http.server import SimpleHTTPRequestHandler
    from unittest.mock import Mock
    from urllib.parse import urlsplit
    from management_portal.web import http_auth, http_static_files, serve_management_portal

    native = "/static/" + script_groups.entrypoint("chat-workspace")
    routes = serve_management_portal._portal_route_definitions()
    assert not any(route.path == native and route.phase == "public" for route in routes)
    assert any(route.path == ENTRY and route.phase == "public" for route in routes)
    route, = (entry for entry in http_static_files.routes() if entry.match == "prefix_fallback")

    request = Mock(spec=SimpleHTTPRequestHandler)
    request.headers = {}
    request.extensions_map = SimpleHTTPRequestHandler.extensions_map
    request.guess_type.side_effect = SimpleHTTPRequestHandler.guess_type.__get__(request)
    monkeypatch.setattr(http_auth, "_get_page_api_actor", lambda request: None)
    route.handler(request, urlsplit(native), None)
    request.send_response.assert_called_once_with(302)
    request.send_header.assert_called_once_with("Location", "/login")

    monkeypatch.setattr(http_auth, "_get_page_api_actor", lambda request: "alice")
    serve = Mock()
    monkeypatch.setattr(http_static_files, "_serve_static_file", serve)
    route.handler(request, urlsplit(native), None)
    file, mime = serve.call_args.args[1:]
    assert file.name == "portal_chat_workspace.mjs"
    assert mime.endswith("/javascript")


def test_native_chat_entry_is_owned_by_frontend_resource_registry():
    """Native hosts use the same registry entry as the classic dependency bridge."""
    from management_portal.web import frontend_assets, frontend_manifest, http_static_files

    module = frontend_assets.CORE_PAGE_MODULES["chat-workspace"]
    assert script_groups.entrypoint("chat-workspace") == module
    assert frontend_manifest.manifest()["modules"]["chat-workspace"] == f"/static/{module}"
    assert (ROOT / "management_portal" / "static" / module).is_file()
    for name in ("index.html", "lineage.html", "template_workshop.html"):
        template = ROOT / "management_portal" / "web" / "templates" / name
        source = template.read_bytes()
        expanded = script_groups.expand_document(source.decode()).encode()
        versioned = http_static_files._version_static_asset_urls(expanded)
        assert f'/static/{module}?portal_v=sha256-'.encode() in versioned
