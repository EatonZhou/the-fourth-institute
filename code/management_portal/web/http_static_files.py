"""Serving Portal static files: one cached, optionally gzipped payload per file version,
revalidating cache headers, content-versioned asset URLs and the authenticated
``/static/`` fallback.
"""
from __future__ import annotations

import gzip
import hashlib
from html import escape, unescape
import json
from functools import lru_cache
import mimetypes
import re
import threading
from collections import OrderedDict
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, unquote, urlparse, urlunparse

from management_common.frontend_module_edges import module_edges as scan_module_edges
from management_portal.web import frontend_assets, http_files
from management_portal.web import http_auth, http_instance, http_responses
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.http_validators import if_none_match_matches


ROOT = frontend_assets.ROOT


_STATIC_CACHE_CONTROL = "public, max-age=0, must-revalidate"
_STATIC_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_STATIC_PAYLOAD_CACHE_LIMIT = 512
_STATIC_PAYLOAD_CACHE_LOCK = threading.RLock()
_STATIC_PAYLOAD_CACHE: OrderedDict[
    tuple, tuple[bytes, str, str]
] = OrderedDict()
_STATIC_PAYLOAD_BUILD_LOCKS: dict[
    tuple, threading.Lock
] = {}

_STATIC_HTML_REFERENCE_RE = re.compile(
    rb'((?:src|href)=["\'])(/static/[^"\']+)(["\'])'
)


_SCRIPT_TAG_RE = re.compile(rb"<script\b[^>]*>", re.IGNORECASE)
_MODULE_TAG_RE = re.compile(rb"""(?:^|\s)type=["']module["']""", re.IGNORECASE)
_SOURCE_RE = re.compile(rb"""\bsrc=["'](/static/[^"'?]+)""", re.IGNORECASE)
_PAGE_MODULE_RE = re.compile(rb"""<link\b[^>]*\bdata-portal-page-module\b[^>]*\bhref=["'](/static/[^"'?]+)""")


@lru_cache(maxsize=2)
def _module_graph(payload: bytes) -> dict:
    return json.loads(payload)['modules']


@lru_cache(maxsize=2)
def _translation_asset_scopes(payload: bytes) -> dict[str, str]:
    return json.loads(payload)['assets']


def _version_static_asset_urls(data: bytes) -> bytes:
    # Resolve dependencies from the same bytes used to compute each URL.
    native_assets: dict[str, Path] = {}
    assets: dict[str, tuple[bytes, str]] = {}
    graph = None
    live_edges = {}

    def module_edges(entry: tuple[bytes, str]) -> dict:
        nonlocal graph
        if graph is None:
            payload, _, _ = _cached_static_payload(ROOT / 'web/module_graph.json', gzip_variant=False)
            graph = _module_graph(payload)
        source, version = entry
        if version in graph:
            return graph[version]
        # A shared source edit or per-file publication can precede its graph.
        # Use the exact bytes already selected for this document's version URL.
        if version not in live_edges:
            live_edges[version] = scan_module_edges(source)
        return live_edges[version]

    def asset(url_path: str) -> tuple[bytes, str] | None:
        if url_path not in assets:
            path = native_assets.get(url_path) or _static_fallback_file(url_path)
            if path is None:
                return None
            try:
                payload, _, version = _cached_static_payload(path, gzip_variant=False)
            except OSError:
                return None
            assets[url_path] = payload, version
        return assets[url_path]

    def replace(match: re.Match[bytes]) -> bytes:
        url = urlparse(unescape(match.group(2).decode("utf-8")))
        entry = asset(url.path)
        if entry is None:
            return match.group(0)
        _, version = entry
        query = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True) if key != "portal_v"]
        query.append(("portal_v", version))
        versioned = urlunparse(url._replace(query=urlencode(query)))
        return match.group(1) + escape(versioned, quote=True).encode("utf-8") + match.group(3)

    def with_module_versions(document: bytes) -> bytes:
        head = re.search(rb"<head\b[^>]*>", document, re.IGNORECASE)
        if head is None:
            return document
        insertion = head.end()
        # _serve_bytes supplies the actor's preference before any consumers.
        # Keep it ahead of the parser-blocking dictionary bootstrap as well.
        language_bootstrap = re.match(rb'\s*<script>window\.__PORTAL_LANGUAGE__="(?:original|auto|zh-CN|en)";</script>', document[insertion:])
        if language_bootstrap:
            insertion += language_bootstrap.end()
        initial_paths = set(assets)
        roots = {
            match[1].decode()
            for tag in _SCRIPT_TAG_RE.finditer(document)
            if _MODULE_TAG_RE.search(tag[0]) and (match := _SOURCE_RE.search(tag[0]))
        }
        roots.update(path.decode() for path in _PAGE_MODULE_RE.findall(document))
        from management_portal.web import frontend_manifest

        lazy = set(frontend_manifest.manifest()["modules"].values()) if frontend_manifest.uses_navigation(document) else set()
        pending = set(roots | lazy)
        if any(b"data-portal-native-views" in tag[0] for tag in _SCRIPT_TAG_RE.finditer(document)):
            from management_common.feature_contributions import contributions

            for _, view in contributions("web.native_view"):
                lazy.add(view["module"])
                pending.add(view["module"])
                native_assets.update(view.get("asset_paths", {}))

        loader_entries = {}

        def loader_entry(path: str) -> dict | None:
            if not path.endswith(("_loader.js", "_loader.mjs", "_vendor.mjs")):
                return None
            sidecar = path.rsplit(".", 1)[0] + ".entry.json"
            if sidecar not in loader_entries:
                source = asset(sidecar)
                if source is None:
                    return None
                loader_entries[sidecar] = json.loads(source[0])
            return loader_entries[sidecar]

        def walk(path: str, found: set[str]) -> None:
            if path in found or (entry := asset(path)) is None:
                return
            found.add(path)
            if not path.endswith((".js", ".mjs")):
                return
            declaration = loader_entry(path)
            if declaration is None:
                pending.update(module_edges(entry)['dynamic'])
            elif "bundles" in declaration:
                for bundle in declaration["bundles"].values():
                    asset(bundle)
            else:
                lazy.add(declaration["entry"])
                pending.add(declaration["entry"])
                if vendor := declaration.get("vendor"):
                    pending.add(vendor)
                for style in declaration["styles"]:
                    asset(style)
                if markup := declaration.get("markup"):
                    asset(markup)
            for target in module_edges(entry)['imports']:
                dependency = urljoin(path, target)
                if dependency.startswith("/static/"):
                    walk(dependency, found)

        for url, entry in tuple(assets.items()):
            if loader_entry(url) is not None:
                pending.add(url)
            elif url.endswith((".js", ".mjs")):
                pending.update(module_edges(entry)['dynamic'])

        modules: dict[str, set[str]] = {}
        seen = set()
        while pending:
            path = min(pending)
            pending.remove(path)
            if path in seen:
                continue
            seen.add(path)
            files: set[str] = set()
            walk(path, files)
            if files:
                modules[path] = files
        needed = initial_paths | set().union(*(modules.get(path, set()) for path in roots))
        manifest_path = ROOT / 'static/portal_translation_manifest.json'
        translation_tags = b''
        try:
            manifest_bytes, _, _ = _cached_static_payload(manifest_path, gzip_variant=False)
        except FileNotFoundError:
            pass
        else:
            asset_scopes = _translation_asset_scopes(manifest_bytes)
            public = bool(needed & {'/static/portal_public_login.mjs', '/static/portal_user_guide.mjs'})
            public = public or b'data-portal-public-language' in document
            scopes = {'public' if public else 'core'}
            scopes.update(asset_scopes[path] for path in needed if path in asset_scopes)
            translation_tags = (
                b'<script src="/static/portal_translation_manifest.js"></script>'
                b'<script src="/static/portal_translation_loader.js"></script>'
                + ('<script>window.PortalTranslationLoader?.bootstrap('+json.dumps({'scopes': sorted(scopes)})+');</script>').encode()
            )
            translation_tags = _STATIC_HTML_REFERENCE_RE.sub(replace, translation_tags)
        if not modules:
            return document[:insertion] + translation_tags + document[insertion:]
        versions = {path: entry[1] for path, entry in sorted(assets.items())}
        dependencies = set().union(*modules.values())
        imports = {path: path + "?" + urlencode({"portal_v": versions[path]}) for path in sorted(dependencies)}
        graphs = {path: sorted(modules[path]) for path in sorted(lazy & modules.keys())}

        def script(kind: str, values: dict, id_attr: str = "") -> bytes:
            payload = json.dumps(values, separators=(",", ":")).replace("<", "\\u003c")
            return f'<script type="{kind}"{id_attr}>{payload}</script>'.encode("ascii")

        tags = script("importmap", {"imports": imports})
        tags += script("application/json", versions, ' id="portalStaticAssetVersions"')
        tags += script("application/json", graphs, ' id="portalLazyModuleGraphs"')
        if loader_entries:
            tags += script("application/json", loader_entries, ' id="portalLazyEntries"')
        return document[:insertion] + tags + translation_tags + document[insertion:]

    return with_module_versions(_STATIC_HTML_REFERENCE_RE.sub(replace, data))


def _static_cache_control(handler: SimpleHTTPRequestHandler, version: str) -> str:
    requested = str(
        (parse_qs(urlparse(handler.path).query).get("portal_v") or [""])[0]
    ).strip()
    # Only a digest of the bytes in this response is an immutable identity.
    if (
        http_instance.deployment() == "release"
        and requested
        and requested == version
    ):
        return _STATIC_IMMUTABLE_CACHE_CONTROL
    return _STATIC_CACHE_CONTROL


def _cached_static_payload(
    path: Path,
    *,
    gzip_variant: bool,
) -> tuple[bytes, str, str]:
    """Read one source version, shared by document hashes and all encodings."""

    stat = path.stat()
    key = (str(path), stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size)

    def read():
        data = path.read_bytes()
        return data, "", "sha256-" + hashlib.sha256(data).hexdigest()

    payload = _static_payload_once(key, read)
    return _gzip_static_payload(path, payload[0], payload[2]) if gzip_variant else payload


def _gzip_static_payload(path: Path, data: bytes, version: str) -> tuple[bytes, str, str]:
    # Use the selected bytes' identity: the file may change after a document or
    # response captured them.
    return _static_payload_once(
        (str(path), version, "gzip"),
        lambda: (gzip.compress(data, compresslevel=4, mtime=0), "gzip", version),
    )


def _static_payload_once(key: tuple, build) -> tuple[bytes, str, str]:
    """Bound both source and encoded payloads; coalesce concurrent builders."""
    with _STATIC_PAYLOAD_CACHE_LOCK:
        cached = _STATIC_PAYLOAD_CACHE.get(key)
        if cached is not None:
            _STATIC_PAYLOAD_CACHE.move_to_end(key)
            return cached
        build_lock = _STATIC_PAYLOAD_BUILD_LOCKS.setdefault(key, threading.Lock())

    with build_lock:
        try:
            with _STATIC_PAYLOAD_CACHE_LOCK:
                cached = _STATIC_PAYLOAD_CACHE.get(key)
                if cached is not None:
                    _STATIC_PAYLOAD_CACHE.move_to_end(key)
                    return cached
            payload = build()
            with _STATIC_PAYLOAD_CACHE_LOCK:
                _STATIC_PAYLOAD_CACHE[key] = payload
                _STATIC_PAYLOAD_CACHE.move_to_end(key)
                while len(_STATIC_PAYLOAD_CACHE) > _STATIC_PAYLOAD_CACHE_LIMIT:
                    _STATIC_PAYLOAD_CACHE.popitem(last=False)
            return payload
        finally:
            with _STATIC_PAYLOAD_CACHE_LOCK:
                if _STATIC_PAYLOAD_BUILD_LOCKS.get(key) is build_lock:
                    _STATIC_PAYLOAD_BUILD_LOCKS.pop(key, None)


def _static_fallback_file(path: str) -> Path | None:
    """Resolve native static URLs consistently for serving and document versioning."""
    if path.startswith(_PUBLIC_STATIC_PREFIXES):
        prefix, _, name = path.removeprefix("/static/").partition("/")
        name = name.strip("/")
        if not name or "\\" in name or (prefix == "assets" and "/" in name):
            return None
        root = (ROOT / "static" / prefix).resolve()
        file = (root / name).resolve()
        if root not in file.parents or not file.is_file():
            return None
        if prefix == "assets" and not http_files._media_content_type(file):
            return None
        return file
    return frontend_assets.catalog(ROOT).static(path)


def _serve_static_file(
    handler: SimpleHTTPRequestHandler,
    path: Path,
    content_type: str,
) -> None:
    try:
        stat = path.stat()
    except OSError:
        return http_responses._send_empty(handler, 404)
    gzip_variant = (
        stat.st_size >= http_responses._RESPONSE_COMPRESSION_MIN_BYTES
        and http_responses._compressible_content_type(content_type)
        and http_responses._accepts_gzip(handler)
    )
    try:
        data, content_encoding, version = _cached_static_payload(path, gzip_variant=False)
    except OSError:
        return http_responses._send_empty(handler, 404)
    requested = (parse_qs(urlparse(handler.path).query).get("portal_v") or [""])[0]
    if requested.startswith("sha256-") and requested != version:
        return http_responses._serve_payload(
            handler, 409, b"Static asset version changed; reload the document",
            "text/plain", cache_control="no-store",
        )
    variant = "-gzip" if gzip_variant else ""
    etag = f'"{version}{variant}"'
    cache_control = _static_cache_control(handler, version)
    if if_none_match_matches(handler.headers.get("If-None-Match", ""), etag):
        handler.send_response(304)
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("ETag", etag)
        if http_responses._compressible_content_type(content_type):
            handler.send_header("Vary", "Accept-Encoding")
        handler.end_headers()
        return
    if gzip_variant:
        data, content_encoding, version = _gzip_static_payload(path, data, version)
    return http_responses._serve_encoded_payload(
        handler,
        200,
        data,
        content_type,
        cache_control=cache_control,
        content_encoding=content_encoding,
        etag=etag,
    )


# Public exposure is reviewed independently of the browser dependency graph.
_PUBLIC_DECLARATION = json.loads(Path(__file__).with_name("public_static.json").read_text())
_PUBLIC_STATIC_PREFIXES = tuple(_PUBLIC_DECLARATION["prefixes"])
_PUBLIC_STATIC_PATHS = tuple(_PUBLIC_DECLARATION["paths"])
_APPLICATION_JS = {
    "portal_projections.mjs", "projection_host.mjs", "projection_sdk.js",
    "workbench_studio.mjs",
}

def _public_content_type(url_path: str, path: Path) -> str:
    if url_path.startswith("/static/assets/"):
        return http_files._media_content_type(path)
    if url_path.startswith("/static/vendor/"):
        return {
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".ttf": "font/ttf",
        }.get(path.suffix) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if url_path.endswith(".css"):
        return "text/css; charset=utf-8"
    if url_path.endswith(".json"):
        return "application/json; charset=utf-8"
    if Path(url_path).name in _APPLICATION_JS:
        return "application/javascript; charset=utf-8"
    return "text/javascript; charset=utf-8"


def _route_public_static(request, parsed, _actor):
    return _route_static(request, parsed, _public_content_type)


def _route_private_static(request, parsed, _actor):
    return _route_static(request, parsed, lambda _, path: request.guess_type(str(path)))


def _route_static(request, parsed, content_type):
    path = _static_fallback_file(parsed.path)
    if path is None:
        return http_responses._send_empty(request, 404)
    return _serve_static_file(request, path, content_type(parsed.path, path))


def public_static_route(path: str, *, match: str = "exact") -> RouteDefinition:
    return RouteDefinition("GET", path, _route_public_static, "portal-public-get", phase="public", match=match)


def routes() -> tuple[RouteDefinition, ...]:
    """Declare public native static routes and the authenticated fallback."""
    paths = (*_PUBLIC_STATIC_PATHS, *frontend_assets.catalog(ROOT).public_paths())
    return (
        *(public_static_route(path) for path in dict.fromkeys(paths)),
        *(public_static_route(path, match="prefix") for path in _PUBLIC_STATIC_PREFIXES),
        http_auth._principal_route("GET", "/static/", _route_private_static, "portal-static", match="prefix_fallback"),
    )
