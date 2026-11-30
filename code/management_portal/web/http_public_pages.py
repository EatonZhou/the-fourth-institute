"""Public Portal pages and the generated resource-route script."""

from __future__ import annotations

from urllib.parse import parse_qs

from management_portal.resources.portal import portal_route_script
from management_portal.web import frontend_assets, http_auth, http_documents, http_sign_in
from management_portal.web.http_routes import RouteDefinition


def _redirect(request, location):
    request.send_response(302)
    request.send_header("Location", location)
    request.end_headers()


def _login(request, parsed, _actor):
    if http_auth._check_session(request):
        return _redirect(request, "/")
    data = http_sign_in._prepare_login_html("error" in parse_qs(parsed.query))
    return http_documents._serve_bytes(request, 200, data, "text/html; charset=utf-8")


def _login_verify(request, parsed, _actor):
    if http_auth._check_session(request):
        return _redirect(request, "/")
    token = http_auth._request_cookie(request, http_sign_in._LOGIN_CHALLENGE_COOKIE)
    if not http_sign_in._login_challenge_username(token):
        request.send_response(302)
        http_sign_in._clear_login_challenge_cookie(request)
        request.send_header("Location", "/login")
        request.end_headers()
        return
    data = http_sign_in._prepare_login_verify_html("error" in parse_qs(parsed.query))
    return http_documents._serve_bytes(request, 200, data, "text/html; charset=utf-8")


def _password_page(request, template):
    data = frontend_assets.catalog().template(template).read_bytes()
    return http_documents._serve_bytes(request, 200, data, "text/html; charset=utf-8",
                                       extra_headers={"Referrer-Policy": "no-referrer"})


def _forgot_password(request, _parsed, _actor):
    return _password_page(request, "forgot_password.html")


def _reset_password(request, _parsed, _actor):
    return _password_page(request, "reset_password.html")


def _resource_routes(request, _parsed, _actor):
    return http_documents._serve_bytes(request, 200, portal_route_script(), "text/javascript; charset=utf-8")


def routes():
    return (
        RouteDefinition("GET", "/forgot-password", _forgot_password, "portal-public-get", phase="public"),
        RouteDefinition("GET", "/login", _login, "portal-public-get", phase="public"),
        RouteDefinition("GET", "/login/verify", _login_verify, "portal-public-get", phase="public"),
        RouteDefinition("GET", "/reset-password", _reset_password, "portal-public-get", phase="public"),
        RouteDefinition("GET", "/static/portal_resource_routes.js", _resource_routes, "portal-public-get", phase="public"),
    )
