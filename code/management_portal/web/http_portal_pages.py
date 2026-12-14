"""Authenticated Portal documents and page redirects."""

from __future__ import annotations

from management_common.feature_contributions import contributions

import logging
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from management_common.operation.errors import OperationError
from management_portal.web import frontend_assets, http_documents, http_responses, web_accounts
from management_portal.web.views import resident_workspace_adapter
from management_portal.web.http_errors import instruction_error_payload
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.http_auth import _principal_route


def wall_page_location(query):
    """Compatibility location for former WALL documents; no domain migration."""
    parameters = {key: values[-1] for key, values in parse_qs(query, keep_blank_values=True).items()
                  if key in {"view", "project", "block", "semantic", "case", "run"}}
    if parameters.get("view") not in {"wall", "test"}:
        parameters["view"] = "test" if "case" in parameters or "run" in parameters else "wall"
    return "/development?" + urlencode(parameters)


_HOME_SCRIPT = b'<script defer src="/static/home.js"></script>'


def home_page(root: Path) -> bytes:
    """Home with the installed features' panels (web.home_panel) before Home's own script."""
    catalog = frontend_assets.catalog(frontend_assets.ROOT if root == frontend_assets.ROOT / "web" else root)
    publication = frontend_assets.current_publication() if catalog.root == frontend_assets.ROOT else None
    if publication:
        return publication.home
    return assemble_home(catalog, Path.read_bytes)


def assemble_home(catalog, read):
    page = read(catalog.template("index.html"))
    fragments = dict.fromkeys([
        *(Path(fragment) for _feature, fragment in contributions("web.home_panel")),
        *catalog.home_panels(),
    ])
    panels = b"".join(read(fragment).strip() + b"\n    " for fragment in fragments)
    return page.replace(_HOME_SCRIPT, panels + _HOME_SCRIPT, 1)


def _redirect(request, location):
    request.send_response(302)
    request.send_header("Location", location)
    request.end_headers()


def workbenches_create(request, parsed, actor):
    parameters = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
    parameters["panel"] = "studio"
    return _redirect(request, "/workbenches?" + urlencode(parameters))


def workbenches_edit(request, parsed, actor):
    parameters = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
    parameters["panel"] = "settings"
    return _redirect(request, "/workbenches?" + urlencode(parameters))


def workbenches(request, parsed, actor):
    return http_documents.serve_template(request, "workbenches.html", extra_headers={"Content-Security-Policy": "frame-src 'self'; object-src 'none'"})


def wall(request, parsed, actor):
    return _redirect(request, wall_page_location(parsed.query))


def development_native_views(request, parsed, actor):
    """The installed features' views of the development projection page (``web.native_view``).

    Without ``view`` the reply lists them; with ``view`` it carries that
    view's markup and its module entry. Domain APIs retain
    their own authorization.
    """
    views = {view["id"]: view for _feature, view in contributions("web.native_view")}
    requested = (parse_qs(parsed.query).get("view") or [""])[-1]
    if not requested:
        return http_responses._serve_json(request, 200, {"views": [
            {key: view[key] for key in ("id", "label", "icon", "title")} for view in views.values()]})
    if requested not in views:
        return http_responses._serve_json(request, 404, {"error": f"没有安装视图 {requested}"})
    template = Path(views[requested]["template"]).read_text(encoding="utf-8")
    return http_responses._serve_json(request, 200, {"html": template, "entry": views[requested]["module"]})


def _home_storage(page: bytes, actor: str) -> bytes:
    """Bind optional hosts per request, keeping the shared publication free of site data."""
    from management_portal.resources import google_cloud_devices
    from management_portal.web.views import agent_status_backend

    try:
        targets = agent_status_backend.disk_resources()
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning("Home disk configuration unavailable (%s)", type(error).__name__)
        targets = []
    warning = b'<div id="homeDiskWarning" role="status" hidden></div>' if any(
        target["kind"] == "local" for target in targets
    ) else b""
    hosts = b""
    try:
        drive = google_cloud_devices.readable_drive_id(actor)
    except Exception as error:
        # An optional device or a failed permission read must not block Home.
        logging.getLogger(__name__).warning("Home drive visibility unavailable (%s)", type(error).__name__)
        drive = None
    if drive:
        hosts += b"<div data-home-drive></div>"
    if targets:
        hosts += b"<div data-home-disks></div>"
    if hosts:
        hosts = b'<section class="homeWorkbenchContentPanel" data-home-component="storage-resources">' + hosts + b"</section>"
    return page.replace(b"<!-- home-local-capacity -->", warning, 1).replace(b"<!-- home-storage-panel -->", hosts, 1)


def home(request, parsed, actor):
    page = _home_storage(home_page(frontend_assets.ROOT / "web"), actor)
    return http_documents._serve_authenticated_document(request, 200, page)


def lineage(request, parsed, actor):
    return http_documents.serve_template(request, "lineage.html")


def frontier(request, parsed, actor):
    return http_documents.serve_template(request, "frontier.html")


def hatg_panel(request, parsed, actor):
    return http_documents.serve_template(request, "hatg-panel.html")


def template_workshop(request, parsed, actor):
    return http_documents.serve_template(request, "template_workshop.html")


def chat_workspace_session(request, parsed, actor):
    qs = parse_qs(parsed.query)
    surface = str((qs.get("surface") or [""])[0]).strip()
    workspace_key = str((qs.get("workspace_key") or [""])[0]).strip()
    context = {
        "project_id": str((qs.get("project_id") or [""])[0]).strip(),
        "paper_id": str((qs.get("paper_id") or [""])[0]).strip(),
        "query": str((qs.get("query") or [""])[0]).strip(),
    }
    # Absent cross-surface query fields are not part of a Paper contract.
    context = {key: value for key, value in context.items() if value}
    try:
        return http_responses._serve_json(request, 200, resident_workspace_adapter.get_workspace(actor or "", surface, workspace_key, context))
    except PermissionError as exc:
        return http_responses._serve_json(request, 403, {"error": str(exc)})
    except OperationError as exc:
        return http_responses._serve_json(request, exc.http_status, instruction_error_payload(exc))
    except ValueError as exc:
        return http_responses._serve_json(request, 400, {"error": str(exc)})
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def principal_backpack(request, parsed, actor):
    return http_documents.serve_template(request, "principal_backpack.html")


def settings(request, parsed, actor):
    return http_documents.serve_template(request, "settings.html")


def portal_management(request, parsed, actor):
    try:
        web_accounts._require_authenticated_actor(actor or "")
    except PermissionError as exc:
        return http_responses._serve_json(request, 403, {"error": str(exc)})
    return http_documents.serve_template(request, "portal_management.html")


def routes():
    """The Portal's authenticated documents and page redirects.

    ``principal_route`` declares a route Users and Residents both call.
    """
    return (
        _principal_route("GET", "/workbenches/create", workbenches_create, "portal-portal-get"),
        _principal_route("GET", "/workbenches/edit", workbenches_edit, "portal-portal-get"),
        _principal_route("GET", "/workbenches", workbenches, "portal-portal-get", page=True),
        _principal_route("GET", "/workbenches/", workbenches, "portal-portal-get", page=True),
        _principal_route("GET", "/workbenches/view", workbenches, "portal-portal-get", page=True),
        _principal_route("GET", "/development", workbenches, "portal-portal-get", page=True),
        _principal_route("GET", "/development/native-views", development_native_views, "portal-portal-get"),
        RouteDefinition("GET", "/wall", wall, "portal-pages-get", page=True),
        RouteDefinition("GET", "/wall/", wall, "portal-pages-get", page=True),
        RouteDefinition("GET", "", home, "portal-pages-get"),
        RouteDefinition("GET", "/", home, "portal-pages-get", page=True),
        RouteDefinition("GET", "/index.html", home, "portal-pages-get", page=True),
        _principal_route("GET", "/lineage", lineage, "portal-pages-get", page=True),
        _principal_route("GET", "/frontier", frontier, "portal-pages-get", page=True),
        _principal_route("GET", "/lineage/", lineage, "portal-pages-get", page=True),
        _principal_route("GET", "/lineage.html", lineage, "portal-pages-get", page=True),
        _principal_route("GET", "/hatg-panel.html", hatg_panel, "portal-pages-get", page=True),
        _principal_route("GET", "/template-workshop", template_workshop, "portal-pages-get", page=True),
        _principal_route("GET", "/chat-workspace/api/session", chat_workspace_session, "portal-pages-get"),
        RouteDefinition("GET", "/principal-backpack", principal_backpack, "portal-pages-get", page=True),
        RouteDefinition("GET", "/principal-backpack/", principal_backpack, "portal-pages-get", page=True),
        RouteDefinition("GET", "/principal_backpack.html", principal_backpack, "portal-pages-get", page=True),
        RouteDefinition("GET", "/settings", settings, "portal-pages-get", page=True),
        RouteDefinition("GET", "/settings/", settings, "portal-pages-get", page=True),
        RouteDefinition("GET", "/settings.html", settings, "portal-pages-get", page=True),
        RouteDefinition("GET", "/portal-management", portal_management, "portal-pages-get", page=True),
        RouteDefinition("GET", "/portal-management/", portal_management, "portal-pages-get", page=True),
        RouteDefinition("GET", "/portal_management.html", portal_management, "portal-pages-get", page=True),
    )
