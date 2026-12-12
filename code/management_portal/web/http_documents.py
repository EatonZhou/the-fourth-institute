"""Portal HTML documents: page templates and the bootstrap each served document receives
(script groups, language, identity, versioned asset URLs, frontend manifest).
"""
from __future__ import annotations

import json
from http.server import SimpleHTTPRequestHandler

from management_portal.web import frontend_assets, frontend_manifest
from management_portal.web import http_auth, http_responses, http_static_files, user_preferences
from management_portal.web.page_renderers import render_knowledge_html


WORKSPACE_ROOT = frontend_assets.ROOT.parent


def _inject_portal_identity_bootstrap(data: bytes, username: str) -> bytes:
    marker = b'<script src="/static/portal_identity.js"></script>'
    clean_username = str(username or "").strip()
    if not clean_username or (marker not in data and b"data-portal-site-header" not in data):
        return data
    identity_json = json.dumps(
        {"username": clean_username},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    identity_json = (
        identity_json.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    bootstrap = (
        '<script>window.__PORTAL_IDENTITY_BOOTSTRAP__='
        f'Object.freeze({identity_json});</script>\n    '
    ).encode("utf-8")
    if marker in data:
        return data.replace(marker, bootstrap + marker, 1)
    return data.replace(b"</head>", bootstrap + b"</head>", 1)


def _page_inputs(data: bytes, path: str, appearance: dict) -> bytes:
    data = frontend_manifest.expand_feature_pages(data)
    data = frontend_manifest.declare_workbench_entry(data, path)
    if b"/static/portal_themes.css" in data:
        # Only the appearance fields needed to paint this actor's document.
        palette = {key: appearance[key] for key in ("auto_colors", "motion") if key in appearance}
        encoded = json.dumps(palette, ensure_ascii=True).replace("<", "\\u003c")
        paint = (
            '<script>window.__PORTAL_INITIAL_APPEARANCE__=' + encoded + ';</script>'
            '<script src="/static/portal_state.js"></script>'
            '<script data-portal-first-paint blocking="render" src="/static/portal_theme.js"></script>'
        ).encode("ascii")
        data = data.replace(b"</head>", paint + b"</head>", 1)
    return data


def prepare_static_page(data: bytes, publication) -> None:
    """Warm both ordinary and workbench entries without binding any actor."""
    base = _page_inputs(data, "", {})
    publication.plan(http_static_files._document_key(base))
    if frontend_manifest.uses_navigation(base):
        for item in frontend_manifest.manifest()["workbenches"].values():
            if item["initialize"]:
                page = _page_inputs(data, item["path"], {})
                if page != base:
                    publication.plan(http_static_files._document_key(page))
                break


def _serve_bytes(
    handler: SimpleHTTPRequestHandler,
    status: int,
    data: bytes,
    content_type: str,
    *,
    cache_control: str = http_responses._SENSITIVE_RESPONSE_CACHE_CONTROL,
    extra_headers: dict[str, str] | None = None,
):
    if content_type.lower().startswith("text/html"):
        from management_portal.web.localization import normalize_language
        username = http_auth._get_request_actor(handler) or ""
        appearance = {}
        if username:
            appearance = user_preferences._portal_user_preferences(username).get("appearance", {})
            language = normalize_language(appearance.get("language"))
            bootstrap = ("<script>window.__PORTAL_LANGUAGE__=" + json.dumps(language) + ";</script>").encode("utf-8")
            data = data.replace(b"<head>", b"<head>" + bootstrap, 1)
        data = _inject_portal_identity_bootstrap(
            data,
            username,
        )
        data = _page_inputs(data, getattr(handler, "path", ""), appearance)
        data = http_static_files._version_static_asset_urls(data)
        from management_portal.web.page_bootstrap import inject_page_bootstrap
        data = inject_page_bootstrap(frontend_manifest.inject(data))
    return http_responses._serve_payload(
        handler,
        status,
        data,
        content_type,
        cache_control=cache_control,
        extra_headers=extra_headers,
    )


def _serve_authenticated_document(
    handler: SimpleHTTPRequestHandler,
    status: int,
    data: bytes,
    *,
    extra_headers: dict[str, str] | None = None,
) -> None:
    """Serve a private Portal shell that must be revalidated before reuse."""
    return _serve_bytes(
        handler,
        status,
        data,
        "text/html; charset=utf-8",
        cache_control=http_responses._AUTHENTICATED_DOCUMENT_CACHE_CONTROL,
        extra_headers=extra_headers,
    )


def serve_template(request, name: str, **options):
    """Authenticated page from the installed features' shared template catalog."""
    from management_portal.web import frontend_publication
    return _serve_authenticated_document(request, 200, frontend_publication.template(name), **options)


def _prepare_knowledge_html(
    *,
    resource_category: str = "knowledge",
    hide_detail_graph: bool = False,
) -> bytes:
    archive_resident = ""
    if resource_category == "knowledge":
        from management_portal.tools import application_targets

        try:
            archive_resident = application_targets.resident("knowledge_archive")["resident_id"]
        except application_targets.ApplicationUnconfigured:
            pass
    return render_knowledge_html(
        archive_resident=archive_resident,
        resource_category=resource_category,
        hide_detail_graph=hide_detail_graph,
        portal_root=WORKSPACE_ROOT,
    )
