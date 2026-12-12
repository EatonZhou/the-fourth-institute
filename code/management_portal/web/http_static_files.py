"""Serving Portal static files: one cached, optionally gzipped payload per file version,
revalidating cache headers, content-versioned asset URLs and the authenticated
``/static/`` fallback.
"""
from __future__ import annotations

from concurrent.futures import Future
import gzip
import hashlib
from html import escape, unescape
import json
from functools import lru_cache
import mimetypes
import re
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, unquote, urlparse, urlunparse

from management_common.frontend_module_edges import module_edges as scan_module_edges
from management_portal.web import frontend_assets, frontend_publication, http_files
from management_portal.web import http_auth, http_instance, http_responses
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.http_validators import if_none_match_matches


ROOT = frontend_assets.ROOT


_STATIC_CACHE_CONTROL = "public, max-age=0, must-revalidate"
_STATIC_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_STATIC_PAYLOAD_CACHE_LIMIT = 512
_STATIC_PAYLOAD_CACHE: dict[tuple, tuple[bytes, str, str]] = {}
_PENDING_PAYLOADS: dict[tuple, Future] = {}
_PAYLOAD_LOCK = Lock()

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


def _reference_path(match: re.Match[bytes]) -> str:
    return urlparse(unescape(match.group(2).decode("utf-8"))).path


def _document_key(document: bytes) -> tuple:
    from management_portal.web import frontend_manifest

    paths = tuple(dict.fromkeys(_reference_path(m) for m in _STATIC_HTML_REFERENCE_RE.finditer(document)))
    roots = {
        match[1].decode()
        for tag in _SCRIPT_TAG_RE.finditer(document)
        if _MODULE_TAG_RE.search(tag[0]) and (match := _SOURCE_RE.search(tag[0]))
    }
    roots.update(path.decode() for path in _PAGE_MODULE_RE.findall(document))
    native = any(b"data-portal-native-views" in tag[0] for tag in _SCRIPT_TAG_RE.finditer(document))
    return (paths, frozenset(roots), frontend_manifest.uses_navigation(document), native,
            b'data-portal-public-language' in document, bool(re.search(rb"<head\b[^>]*>", document, re.IGNORECASE)))


def _rewrite_references(data: bytes, assets: dict) -> bytes:
    def replace(match: re.Match[bytes]) -> bytes:
        url = urlparse(unescape(match.group(2).decode("utf-8")))
        entry = assets.get(url.path)
        if entry is None:
            return match.group(0)
        _, version = entry
        query = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True) if key != "portal_v"]
        query.append(("portal_v", version))
        versioned = urlunparse(url._replace(query=urlencode(query)))
        return match.group(1) + escape(versioned, quote=True).encode("utf-8") + match.group(3)

    return _STATIC_HTML_REFERENCE_RE.sub(replace, data)


def _version_static_asset_urls(data: bytes) -> bytes:
    key = _document_key(data)
    publication = frontend_publication.current()
    assets, tags = publication.plan(key) if publication else _document_plan(key)
    document = _rewrite_references(data, assets)
    if not tags:
        return document
    head = re.search(rb"<head\b[^>]*>", document, re.IGNORECASE)
    if head is None:
        return document
    insertion = head.end()
    # _serve_bytes supplies the actor's preference before any consumers.
    # Keep it ahead of the parser-blocking dictionary bootstrap as well.
    language_bootstrap = re.match(rb'\s*<script>window\.__PORTAL_LANGUAGE__="(?:original|auto|zh-CN|en)";</script>', document[insertion:])
    if language_bootstrap:
        insertion += language_bootstrap.end()
    return document[:insertion] + tags + document[insertion:]


def _document_plan(key: tuple, publication=None) -> tuple[dict, bytes]:
    """Only Dev reads live source files. Release binds the private build index."""
    from management_portal.web import frontend_manifest

    paths, roots, navigation, native_views, public_language, has_head = key
    native_assets: dict[str, Path] = {}
    assets: dict[str, tuple[bytes, str]] = {}
    graph = publication.modules if publication else None
    live_edges = {}

    @lru_cache(maxsize=1)
    def candidates():
        return frontend_assets.catalog(ROOT).static_candidates()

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
            path = native_assets.get(url_path)
            if publication:
                if path is not None:
                    relative = path.relative_to(publication.root).as_posix()
                else:
                    relative = publication.asset_name(url_path)
                if relative is None or relative not in publication.files:
                    return None
                assets[url_path] = publication.inline.get(relative, b""), publication.files[relative]
                return assets[url_path]
            path = path or _static_fallback_file(url_path, candidates=candidates())
            if path is None:
                return None
            try:
                payload, _, version = _cached_static_payload(path, gzip_variant=False)
            except OSError:
                return None
            assets[url_path] = payload, version
        return assets[url_path]

    for path in paths:
        asset(path)
    if not has_head:
        return assets, b""
    initial_paths = set(assets)
    lazy = set(frontend_manifest.manifest()["modules"].values()) if navigation else set()
    pending = set(roots | lazy)
    if native_views:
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
    translation_tags = b''
    if publication:
        manifest_bytes = publication.inline.get('static/portal_translation_manifest.json')
    else:
        try:
            manifest_bytes, _, _ = _cached_static_payload(
                ROOT / 'static/portal_translation_manifest.json', gzip_variant=False,
            )
        except FileNotFoundError:
            manifest_bytes = None
    if manifest_bytes is not None:
        asset_scopes = _translation_asset_scopes(manifest_bytes)
        public = bool(needed & {'/static/portal_public_login.mjs', '/static/portal_user_guide.mjs'})
        public = public or public_language
        scopes = {'public' if public else 'core'}
        scopes.update(asset_scopes[path] for path in needed if path in asset_scopes)
        translation_tags = (
            b'<script src="/static/portal_translation_manifest.js"></script>'
            b'<script src="/static/portal_translation_loader.js"></script>'
            + ('<script>window.PortalTranslationLoader?.bootstrap('+json.dumps({'scopes': sorted(scopes)})+');</script>').encode()
        )
        for match in _STATIC_HTML_REFERENCE_RE.finditer(translation_tags):
            asset(_reference_path(match))
        translation_tags = _rewrite_references(translation_tags, assets)
    if not modules:
        return assets, translation_tags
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
    return assets, tags + translation_tags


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
    cached = _STATIC_PAYLOAD_CACHE.get(key)
    if cached is not None:
        return cached
    # Concurrent page and module requests share only an identical file version
    # or encoding. No reader holds the bookkeeping lock during I/O or gzip.
    with _PAYLOAD_LOCK:
        cached = _STATIC_PAYLOAD_CACHE.get(key)
        if cached is not None:
            return cached
        future = _PENDING_PAYLOADS.get(key)
        owner = future is None
        if owner:
            future = _PENDING_PAYLOADS[key] = Future()
    if not owner:
        return future.result()
    try:
        payload = build()
        with _PAYLOAD_LOCK:
            _STATIC_PAYLOAD_CACHE[key] = payload
            if len(_STATIC_PAYLOAD_CACHE) > _STATIC_PAYLOAD_CACHE_LIMIT:
                del _STATIC_PAYLOAD_CACHE[next(iter(_STATIC_PAYLOAD_CACHE))]
        future.set_result(payload)
        return payload
    except BaseException as error:
        future.set_exception(error)
        raise
    finally:
        with _PAYLOAD_LOCK:
            del _PENDING_PAYLOADS[key]


def _static_fallback_file(path: str, *, candidates: dict[str, list[Path]] | None = None) -> Path | None:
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
    publication = frontend_publication.current()
    if publication:
        # The index selects an owner. Keep the real path-containment check
        # for the one file being served, including replacements by symlinks.
        relative = publication.asset_name(path)
        if relative is None:
            return None
        name = unquote(path.removeprefix('/static/'))
        return frontend_assets.published_file(publication.root, relative, name)
    return frontend_assets.catalog(ROOT).static(path, candidates=candidates)


def _serve_static_file(
    handler: SimpleHTTPRequestHandler,
    path: Path,
    content_type: str,
) -> None:
    try:
        data, _, version = _cached_static_payload(path, gzip_variant=False)
    except OSError:
        return http_responses._send_empty(handler, 404)
    return _serve_static_bytes(handler, path, content_type, data, version)


def _serve_static_bytes(handler, path, content_type, data, version):
    content_encoding = ""
    gzip_variant = (
        len(data) >= http_responses._RESPONSE_COMPRESSION_MIN_BYTES
        and http_responses._compressible_content_type(content_type)
        and http_responses._accepts_gzip(handler)
    )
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
    # Route selection and authentication already ran. Only exact, installed
    # URLs can use the immutable build bytes, never arbitrary manifest paths.
    publication = frontend_publication.current()
    if publication is not None:
        relative = publication.asset_name(parsed.path)
        if relative in publication.inline:
            path = publication.root / relative
            return _serve_static_bytes(request, path, content_type(parsed.path, path),
                                       publication.inline[relative], publication.files[relative])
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
