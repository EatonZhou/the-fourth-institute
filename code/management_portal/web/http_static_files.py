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

from management_portal.web import frontend_assets, http_files, script_groups
from management_portal.web import http_auth, http_instance, http_responses, http_static_versions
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


@lru_cache(maxsize=2)
def _translation_asset_scopes(payload: bytes) -> dict[str, str]:
    return json.loads(payload)['assets']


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
            # join is still a classic public document.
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
        return document[:insertion] + tags + translation_tags + document[insertion:]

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


_PUBLIC_STATIC_PREFIXES = ("/static/assets/", "/static/vendor/", "/static/translations/")

_APPLICATION_JS = {
    "portal_projections.js", "projection_host.js", "projection_sdk.js",
    "workbench_studio.js",
}

_PUBLIC_STATIC_PATHS = (
    '/static/portal_translation_manifest.js',
    '/static/portal_translation_loader.js',
    '/static/hatg_mailbox_panel.js',
    '/static/template_workshop_surface.js',
    '/static/hatg_graph_model.js',
    '/static/hatg_lineage_state.js',
    '/static/hatg_program_edits.js',
    '/static/hatg_family_blocks.js',
    '/static/hatg_node_status.js',
    '/static/hatg_canvas_selection.js',
    '/static/hatg_function_block_menu.js',
    '/static/hatg_program_inspector_references.js',
    '/static/hatg_program_inspector_primitive_fields.js',
    '/static/hatg_program_inspector_delivery.js',
    '/static/hatg_program_inspector_observation.js',
    '/static/hatg_program_inspector_manual_events.js',
    '/static/hatg_program_inspector_saving.js',
    '/static/hatg_program_inspector_render.js',
    '/static/hatg_program_inspector.js',
    '/static/hatg_relations.js',
    '/static/hatg_layout.js',
    '/static/hatg_toolbar.js',
    '/static/hatg_graph_projection.js',
    '/static/hatg_graph_view.js',
    '/static/hatg_resident_runtime.js',
    '/static/hatg_workspace_results.js',
    '/static/hatg_resident_dialogs.js',
    '/static/hatg_lineage_dialogs.js',
    '/static/hatg_seeds.js',
    '/static/hatg_leader.js',
    '/static/hatg_graph_search.js',
    '/static/hatg_panel.css',
    '/static/hatg_panel_edges.css',
    '/static/hatg_panel_nodes.css',
    '/static/hatg_panel_navigation.css',
    '/static/hatg_panel_library.css',
    '/static/hatg_panel_inspector.css',
    '/static/hatg_panel_relations.css',
    '/static/hatg_panel_dialogs.css',
    '/static/hatg_panel_responsive.css',
    '/static/hatg_panel_effect_scripts.css',
    '/static/hatg_panel_lineage_loading.js',
    '/static/hatg_panel_template_shelf.js',
    '/static/hatg_panel_bindings.js',
    '/static/hatg_panel_mount.js',
    '/static/hatg_panel.js',
    '/static/portal_script_runs.js',
    '/static/hatg_panel_features.js',
    '/static/hatg_panel_state.js',
    '/static/hatg_workspace_projection.js',
    '/static/home.css',
    '/static/home.js',
    '/static/home_system_resources.js',
    '/static/home_accounts.js',
    '/static/home_usage.js',
    '/static/home_scheduled_triggered.js',
    '/static/home_activity.js',
    '/static/home_workbench.css',
    '/static/lineage_element_fields.js',
    '/static/lineage_function_blocks.css',
    '/static/lineage_graph.js',
    '/static/lineage_graph_camera.js',
    '/static/lineage_graph_canvas_events.js',
    '/static/lineage_graph_cards.js',
    '/static/lineage_graph_drag.js',
    '/static/lineage_graph_edge_routes.js',
    '/static/lineage_graph_edges.js',
    '/static/lineage_graph_element_index.js',
    '/static/lineage_graph_function_blocks.js',
    '/static/lineage_graph_hover.js',
    '/static/lineage_graph_layout.js',
    '/static/lineage_graph_minimap.js',
    '/static/lineage_graph_nodes.js',
    '/static/lineage_graph_ports.js',
    '/static/lineage_graph_quick_fork.js',
    '/static/lineage_graph_render.js',
    '/static/lineage_graph_selection.js',
    '/static/lineage_graph_viewport.js',
    '/static/lineage_graph_wiring.js',
    '/static/lineage_invocation_inspector.js',
    '/static/lineage_primitive_definitions.json',
    '/static/lineage_primitive_inspector.js',
    '/static/lineage_program.js',
    '/static/lineage_template_graph.js',
    '/static/lineage_template_resident_menu.js',
    '/static/lineage_templates.js',
    '/static/lineage_templates_application.js',
    '/static/lineage_templates_dialogs.js',
    '/static/lineage_templates_editing.js',
    '/static/lineage_templates_editor_actions.js',
    '/static/lineage_templates_editor_draft.js',
    '/static/lineage_templates_editor_elements.js',
    '/static/lineage_templates_editor_inspector.js',
    '/static/lineage_templates_editor_pages.js',
    '/static/lineage_templates_resident_settings.js',
    '/static/lineage_templates_shelf.js',
    '/static/template_store.css',
    '/static/template_store.js',
    '/static/lineage_workbench.css',
    '/static/lineage_workbench.js',
    '/static/lineage_workbench_controller.js',
    '/static/lineage_workbench_preview.js',
    '/static/lineage_workbench_preview_chat_links.js',
    '/static/lineage_workbench_preview_documents.js',
    '/static/lineage_workbench_preview_editing.js',
    '/static/lineage_workbench_preview_files.js',
    '/static/lineage_workbench_preview_links.js',
    '/static/lineage_workbench_preview_refresh.js',
    '/static/lineage_workbench_preview_rendering.js',
    '/static/lineage_workbench_recent.js',
    '/static/lineage_workbench_resident_dialogs.js',
    '/static/lineage_workbench_sidebar.js',
    '/static/lineage_workbench_sidebar_agent_list.js',
    '/static/lineage_workbench_sidebar_favorites.js',
    '/static/lineage_workbench_sidebar_filters.js',
    '/static/lineage_workbench_sidebar_reveal.js',
    '/static/lineage_workbench_sidebar_snapshot.js',
    '/static/lineage_workbench_sidebar_targets.js',
    '/static/lineage_workbench_state.js',
    '/static/lineage_workbench_card_menus.js',
    '/static/lineage_workbench_chatrooms.js',
    '/static/lineage_workbench_location.js',
    '/static/lineage_workbench_chat_targets.js',
    '/static/lineage_workbench_selection.js',
    '/static/lineage_workbench_chat_detail.js',
    '/static/lineage_workbench_layout.js',
    '/static/lineage_workbench_editors.js',
    '/static/lineage_workbench_dialog_controls.js',
    '/static/lineage_workbench_watchboard.js',
    '/static/lineage_workbench_which_resident.js',
    '/static/markdown.js',
    '/static/portal_agent_inbox.js',
    '/static/portal_mailbox_todos.js',
    '/static/portal_mailbox_alerts.js',
    '/static/portal_api.js',
    '/static/portal_board_shell.js',
    '/static/portal_button_tooltips.js',
    '/static/portal_model_api_settings.js',
    '/static/portal_resident_runtime_controller.js',
    *script_groups.scripts("chat-workspace"),
    '/static/portal_resident_avatar.css',
    '/static/portal_resident_avatar.js',
    '/static/portal_resident_menu.js',
    '/static/portal_resident_menu_duties.js',
    '/static/portal_resident_menu_events.js',
    '/static/portal_resident_menu_family.js',
    '/static/portal_resident_menu_group.js',
    '/static/portal_resident_menu_identity.js',
    '/static/portal_resident_menu_journal.js',
    '/static/portal_resident_menu_memory.js',
    '/static/portal_resident_menu_resident.js',
    '/static/portal_resident_menu_runtime.js',
    '/static/portal_resident_menu_tabs.js',
    '/static/portal_resident_menu_transfer.js',
    '/static/portal_resident_menu.css',
    '/static/portal_workspace_menu.js',
    '/static/portal_workspace_menu.css',
    '/static/portal_command_palette.js',
    '/static/portal_component_recovery.js',
    '/static/portal_components.css',
    '/static/portal_components_markdown.css',
    '/static/portal_components_chat_frame.css',
    '/static/portal_components_messages.css',
    '/static/portal_components_composer.css',
    '/static/portal_components_queue.css',
    '/static/portal_components_resource_chips.css',
    '/static/portal_components_agent_inbox.css',
    '/static/portal_components_turn_cards.css',
    '/static/portal_components_conversation.css',
    '/static/portal_conversation_store.js',
    '/static/portal_demo_frame.js',
    '/static/portal_demo_player.js',
    '/static/portal_design_system.css',
    '/static/portal_detail_surface.js',
    '/static/portal_editor_open_service.js',
    '/static/portal_events.js',
    '/static/portal_file_links.js',
    '/static/portal_form_controls.js',
    '/static/portal_hatg_loader.js',
    '/static/portal_home_components.js',
    '/static/portal_text.js',
    '/static/portal_i18n.js',
    '/static/portal_identity.js',
    '/static/portal_image_editor.css',
    '/static/portal_image_editor.js',
    '/static/portal_instruction_client.js',
    '/static/portal_user_enrollment.js',
    '/static/portal_sha256.js',
    '/static/portal_user_enrollment.css',
    '/static/portal_lineage_catalogs.js',
    '/static/portal_society_service.js',
    '/static/portal_live_tour.css',
    '/static/portal_live_tour.js',
    '/static/portal_management.js',
    '/static/portal_management_accounts.js',
    '/static/portal_management_execution.js',
    '/static/portal_management_guards.js',
    '/static/portal_management_layout.js',
    '/static/portal_management_paths.js',
    '/static/portal_management_permission_system.js',
    '/static/portal_management_sections.js',
    '/static/portal_management_services.js',
    '/static/portal_management_users.js',
    '/static/portal_mermaid.mjs',
    '/static/portal_mermaid_realm.mjs',
    '/static/portal_nav.js',
    '/static/portal_overlay.js',
    '/static/portal_page_state.js',
    '/static/portal_personal_workspaces.js',
    '/static/portal_passkeys.js',
    '/static/portal_pdf_preview.js',
    '/static/portal_preview_contract.js',
    '/static/portal_preview_renderers.js',
    '/static/portal_preview_runtime.js',
    '/static/portal_projections.js',
    '/static/portal_refresh_coordinator.js',
    '/static/portal_resident_discovery_service.js',
    '/static/portal_resource_chips.js',
    '/static/portal_resource_favorites.js',
    '/static/portal_resource_header.js',
    '/static/portal_foundation.mjs',
    '/static/portal_public_login.mjs',
    '/static/portal_login.mjs',
    '/static/portal_user_guide.mjs',
    '/static/portal_state.js',
    '/static/portal_theme.js',
    '/static/portal_themes.css',
    '/static/portal_translations.js',
    '/static/portal_ui.js',
    '/static/portal_ui_primitives.js',
    '/static/portal_workbench.css',
    *script_groups.scripts("portal-workbench"),
    *script_groups.scripts("portal-workspace-surface"),
    '/static/projection_host.js',
    '/static/projection_sdk.js',
    '/static/resident_projection.js',
    '/static/resident_protocol.js',
    '/static/settings.css',
    '/static/settings.js',
    '/static/portal_tool_settings.js',
    '/static/development_workspace.js',
    '/static/workbench_studio.css',
    '/static/workbench_studio.js',
    '/static/portal_workbench_catalog.css',
    '/static/portal_workbench_catalog.js',
    # Reviewed shared host dependency. The rest of this registry stays protected.
    "/static/projection_libraries/portal-graph/1.0.0/geometry.js",
)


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
    return (
        *(public_static_route(path) for path in dict.fromkeys(_PUBLIC_STATIC_PATHS)),
        *(public_static_route(path, match="prefix") for path in _PUBLIC_STATIC_PREFIXES),
        http_auth._principal_route("GET", "/static/", _route_private_static, "portal-static", match="prefix_fallback"),
    )
