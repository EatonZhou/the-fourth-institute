"""Serving Portal static files: one cached, optionally gzipped payload per file version,
revalidating cache headers, content-versioned asset URLs and the authenticated
``/static/`` fallback.
"""
from __future__ import annotations

import gzip
import hashlib
from html import escape, unescape
import json
import re
import threading
from collections import OrderedDict
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, unquote, urlparse, urlunparse

from management_portal.web import frontend_assets
from management_portal.web import http_auth, http_instance, http_responses, http_static_versions
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.http_validators import if_none_match_matches


ROOT = Path(__file__).resolve().parent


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
_MODULE_EDGE_RE = re.compile(
    rb"""^(?:import|export)\s+(?:[^;'"\n]+?\s+from\s+)?["']((?:/static/|\./|\.\./)[^"']+)["']""",
    re.MULTILINE,
)
_DYNAMIC_MODULE_RE = re.compile(rb"""\bimport\(\s*["'](/static/[^"']+)["']\s*\)""")
_LAZY_MODULE_RE = re.compile(rb"""\bloadModule\(\s*["'](/static/[^"']+)["']""")
_LAZY_ASSET_RE = re.compile(rb"""["'](/static/[^"']+\.(?:m?js|css|html))["']""")
_MODULE_LOADERS = tuple(
    f"/static/{name}.{extension}" for name in ("portal_hatg_loader", "portal_template_workshop_loader")
    for extension in ("js", "mjs")
)


def _version_static_asset_urls(data: bytes) -> bytes:
    # Resolve dependencies from the same bytes retained for versioned requests.
    native_assets: dict[str, Path] = {}
    assets: dict[str, tuple[bytes, str]] = {}
    retained = []

    def asset(url_path: str) -> tuple[bytes, str] | None:
        if url_path not in assets:
            path = native_assets.get(url_path) or _static_fallback_file(url_path)
            if path is None:
                return None
            try:
                payload, _, version = _cached_static_payload(path, gzip_variant=False)
            except OSError:
                return None
            retained.append((path, version, payload))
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
        roots = {
            match[1].decode()
            for tag in _SCRIPT_TAG_RE.finditer(document)
            if _MODULE_TAG_RE.search(tag[0]) and (match := _SOURCE_RE.search(tag[0]))
        }
        roots.update(path.decode() for path in _PAGE_MODULE_RE.findall(document))
        from management_portal.web import frontend_manifest

        lazy = set(frontend_manifest.manifest()["modules"].values()) if any(path in assets for path in ("/static/portal_nav.js", "/static/portal_shell.mjs", "/static/workbenches_entry.mjs")) else set()
        pending = set(roots | lazy)
        installed_native = False

        def read_native_views() -> None:
            nonlocal installed_native
            if installed_native:
                return
            installed_native = True
            from management_common.feature_contributions import contributions

            for _, view in contributions("web.native_view"):
                lazy.add(view["module"])
                pending.add(view["module"])
                native_assets.update(view.get("asset_paths", {}))

        if "/static/development_workspace.js" in assets:
            read_native_views()

        def walk(path: str, found: set[str]) -> None:
            if path in found or (entry := asset(path)) is None:
                return
            found.add(path)
            if path == "/static/development_workspace.js":
                read_native_views()
            pending.update(target.decode() for target in _DYNAMIC_MODULE_RE.findall(entry[0]))
            if path in _MODULE_LOADERS:
                loader_modules = {target.decode() for target in _LAZY_MODULE_RE.findall(entry[0])}
                lazy.update(loader_modules)
                pending.update(loader_modules)
                for source in _LAZY_ASSET_RE.findall(entry[0]):
                    asset(source.decode())
            if path == "/static/portal_graph_vendor.mjs":
                for vendor in _LAZY_ASSET_RE.findall(entry[0]):
                    asset(vendor.decode())
            for target in _MODULE_EDGE_RE.findall(entry[0]):
                dependency = urljoin(path, target.decode())
                if dependency.startswith("/static/"):
                    walk(dependency, found)

        for url, (source, _) in tuple(assets.items()):
            if url.endswith((".js", ".mjs")):
                pending.update(path.decode() for path in _DYNAMIC_MODULE_RE.findall(source))
            if url in _MODULE_LOADERS:
                pending.add(url)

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
        if not modules:
            return document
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
        return document[:head.end()] + tags + document[head.end():]

    document = with_module_versions(_STATIC_HTML_REFERENCE_RE.sub(replace, data))
    if retained:
        http_static_versions.remember_many(retained)
    return document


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
    # response captured them. Retained versions are verified before reaching here.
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
    """A static file outside the public route list, served with the same caching.

    The plain file handler sends only Last-Modified.  A browser then caches the
    file by heuristics (a tenth of its age, ~17 hours for a week-old file) and
    keeps running a stale copy after it changes, e.g. an old
    portal_user_avatar.js without the functions newer pages call.
    """
    return frontend_assets.catalog().static(path)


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
        # Finish documents already in flight across deployment with the exact
        # bytes promised by their URLs, including after Web process replacement.
        previous = http_static_versions.recall(path, requested)
        if previous is None:
            return http_responses._serve_payload(handler, 409, b"Static asset version changed; reload the document", "text/plain", cache_control="no-store")
        data = previous
        version = requested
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


def _route_private_static(request, parsed, _actor):
    static_file = _static_fallback_file(parsed.path)
    if static_file is None:
        return http_responses._send_empty(request, 404)
    return _serve_static_file(request, static_file, request.guess_type(str(static_file)))


def routes() -> tuple[RouteDefinition, ...]:
    """The static files outside the public list, for signed-in Users and Residents."""
    return (
        http_auth._principal_route("GET", "/static/", _route_private_static, "portal-static", match="prefix_fallback"),
    )
