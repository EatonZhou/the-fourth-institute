"""Native Resource page entry points and their canonical redirects."""

from urllib.parse import parse_qs, unquote

from management_portal.resources import get_resource_service
from management_portal.web import http_auth, http_responses, web_resources
from management_portal.web.http_routes import ROUTE_NOT_FOUND, RouteDefinition


def _redirect(request, location):
    request.send_response(302)
    request.send_header("Location", location)
    request.end_headers()


def _redirect_address(request, address, actor):
    location = web_resources._resource_portal_location(address, actor or "")
    if not location:
        return http_responses._serve_resource_portal_not_found(request, address)
    return _redirect(request, location)


def _resource_page(request, parsed, actor):
    address = str((parse_qs(parsed.query).get("address") or [""])[0]).strip()
    if address:
        return _redirect_address(request, address, actor)
    query = f"?{parsed.query}" if parsed.query else ""
    return _redirect(request, f"/resource/knowledge{query}")


def _shortlink(request, parsed, actor):
    address = unquote(parsed.path.removeprefix("/r/")).strip("/")
    if not address:
        return http_responses._send_empty(request, 404)
    return _redirect_address(request, address, actor)


def legacy_address(request, parsed, actor):
    address = unquote(parsed.path.lstrip("/")).strip("/")
    resource_id = address.partition("/")[0]
    try:
        get_resource_service().validate_id(resource_id)
    except ValueError:
        return ROUTE_NOT_FOUND
    return _redirect_address(request, address, actor)


def routes():
    return (
        http_auth._principal_route("GET", "/r/", _shortlink, "portal-pages-get", match="prefix"),
        *(RouteDefinition("GET", path, _resource_page, "portal-pages-get", page=True)
          for path in ("/resource", "/resource/", "/resource.html")),
    )
