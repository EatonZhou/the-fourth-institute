"""Native Chat module delivery and its authenticated HTTP route."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

def test_module_entry_uses_existing_authenticated_static_route(monkeypatch):
    """私有页面加载模块经原有认证静态路由，既有公开 .js 地址照常登记。"""
    from http.server import SimpleHTTPRequestHandler
    from unittest.mock import Mock
    from urllib.parse import urlsplit
    from management_portal.web import http_auth, http_static_files, serve_management_portal

    native = "/static/portal_chat_workspace.mjs"
    routes = serve_management_portal._portal_route_definitions()
    assert not any(route.path == native and route.phase == "public" for route in routes)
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
    assert frontend_manifest.manifest()["modules"]["chat-workspace"] == f"/static/{module}"
    assert (ROOT / "management_portal" / "static" / module).is_file()
    for name in ("index.html", "lineage.html", "template_workshop.html"):
        template = ROOT / "management_portal" / "web" / "templates" / name
        source = template.read_bytes()
        versioned = http_static_files._version_static_asset_urls(source)
        assert f'/static/{module}?portal_v=sha256-'.encode() in versioned
