#!/usr/bin/env python3
"""Portal Web's HTTP shell: the request handler and the route table.

The shell assembles the route table from each area's HTTP adapter,
the installed features' ``web.routes`` and its own fallbacks. It dispatches
each request through the public routes, then the
routes Users and Residents both call, then the session gate and the
protected routes.
"""
from __future__ import annotations

import sys
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

from management_common.feature_contributions import contribution, contributions
from management_portal.web import (
    http_agent_status,
    http_auth,
    http_overview,
    http_portal_pages,
    http_public_pages,
    http_request_body,
    http_resource_navigation,
    http_responses,
    http_static_files,
    http_user_enrollment,
    http_user_guide,
)
from management_portal.web.http_account import AccountHttp
from management_portal.web.http_admin import AdminHttp
from management_portal.web.http_agent_workbench import AgentWorkbenchHttp
from management_portal.web.http_knowledge import KnowledgeHttp
from management_portal.web.http_lineage import LineageHttp
from management_portal.web.http_portal_session import PortalSessionHttp
from management_portal.web.http_principal_backpack import PrincipalBackpackHttp
from management_portal.web.http_public_auth import PublicAuthHttp
from management_portal.web.http_resources import ResourceHttp
from management_portal.web.http_routes import (
    ROUTE_NOT_FOUND,
    RouteDefinition,
    RouteDispatcher,
)
from management_portal.web.http_script_runs import ScriptRunHttp
from management_portal.web.http_skills import SkillsHttp
from management_portal.web.http_terminal import TerminalHttp
from management_portal.web.http_ui_state import UiStateHttp


ROOT = Path(__file__).resolve().parent


def _route_workbenches_get(request, parsed, actor: str):
    handle = contribution("web.workbench_http")
    if handle is None:
        return http_responses._serve_json(request, 404, {"error": "工作台接口不存在"})
    return handle(request, parsed, actor)


def _route_workbenches_post(request, parsed, actor: str):
    handle = contribution("web.workbench_http")
    if handle is None:
        return http_responses._serve_json(request, 404, {"error": "工作台接口不存在"})
    return handle(request, parsed, actor, write=True)


def _actor_method_route(method_name: str, **literal_params):
    def route(request, parsed, actor: str):
        return getattr(request, method_name)(parsed, actor, **literal_params)

    route.__name__ = f"_route_{method_name.removeprefix('_handle_')}"
    return route


def _route_navigation_pages(request, _parsed, _actor: str):
    return http_responses._serve_json(request, 200, {"paths": _PORTAL_HTTP_ROUTES.page_paths()})


def _route_not_found(request, _parsed, _actor: str):
    if request.command == "POST" and urlparse(request.path).path.startswith("/test/api/"):
        try:
            http_request_body._read_bounded_json_object(request)
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)
        return http_responses._serve_json(request, 404, {"error": "unknown Test Lab action"})
    if http_responses._is_json_api_path(urlparse(request.path).path):
        return http_responses._serve_http_error(request, 404, "API route not found")
    return http_responses._send_empty(request, 404)


_UI_STATE_HTTP = UiStateHttp()
_ADMIN_HTTP = AdminHttp()
_PORTAL_SESSION_HTTP = PortalSessionHttp()
_BACKPACK_HTTP = PrincipalBackpackHttp()
_SCRIPT_RUN_HTTP = ScriptRunHttp()
_RESOURCE_HTTP = ResourceHttp()
_ACCOUNT_HTTP = AccountHttp()
_AGENT_WORKBENCH_HTTP = AgentWorkbenchHttp()
_KNOWLEDGE_HTTP = KnowledgeHttp()
_SKILLS_HTTP = SkillsHttp()
_LINEAGE_HTTP = LineageHttp()
_TERMINAL_HTTP = TerminalHttp()
_PUBLIC_AUTH_HTTP = PublicAuthHttp()


def _feature_route_definitions() -> tuple[RouteDefinition, ...]:
    """The routes of the installed features (``web.routes``, ``portal_features.py``)."""
    shell = sys.modules[__name__]
    return tuple(route for _feature, routes in contributions("web.routes") for route in routes(shell))


def _shell_routes() -> tuple[RouteDefinition, ...]:
    """The routes the shell answers itself: the projection host API and the page list."""
    return (
        http_auth._principal_route("GET", "/api/workbenches", _route_workbenches_get, "workbenches"),
        http_auth._principal_route("GET", "/api/workbenches/", _route_workbenches_get, "workbenches", match="prefix"),
        http_auth._principal_route("POST", "/api/workbenches", _route_workbenches_post, "workbenches"),
        http_auth._principal_route("POST", "/api/workbenches/", _route_workbenches_post, "workbenches", match="prefix"),
        http_auth._principal_route("GET", "/api/navigation/pages", _route_navigation_pages, "portal-portal-get"),
    )


def _portal_route_definitions() -> tuple[RouteDefinition, ...]:
    """The route table: each area's routes, the installed features' routes, then the fallbacks.

    Routes of one method and phase overlap only where an exact route precedes the
    prefix fallback covering it, and the fallbacks come last; ``RouteDispatcher``
    checks both, so the groups may come in any order before the fallbacks.
    """
    home_explanation_routes = contribution("web.home_explanation_routes")
    return (
        *http_overview.routes(),
        *http_auth.routes(),
        *_shell_routes(),
        *(home_explanation_routes() if home_explanation_routes else ()),
        *_AGENT_WORKBENCH_HTTP.routes(),
        *_LINEAGE_HTTP.routes(),
        *_KNOWLEDGE_HTTP.routes(),
        *_SKILLS_HTTP.routes(),
        *http_public_pages.routes(),
        *http_user_enrollment.routes(),
        *http_user_guide.routes(),
        *http_static_files.routes(),
        *http_portal_pages.routes(),
        *_ACCOUNT_HTTP.routes(),
        *_PORTAL_SESSION_HTTP.routes(),
        *_ADMIN_HTTP.routes(),
        *_UI_STATE_HTTP.routes(),
        *_TERMINAL_HTTP.routes(),
        *http_agent_status.routes(),
        *_BACKPACK_HTTP.routes(),
        *_RESOURCE_HTTP.routes(),
        *http_resource_navigation.routes(),
        *_SCRIPT_RUN_HTTP.routes(),
        *_PUBLIC_AUTH_HTTP.routes(),
        *_feature_route_definitions(),
        RouteDefinition("GET", "/", _actor_method_route("_handle_get_fallback"), "portal-fallback", match="fallback"),
        RouteDefinition("POST", "/", _route_not_found, "portal-fallback", match="fallback"),
    )


_PORTAL_HTTP_ROUTES = RouteDispatcher(_portal_route_definitions())


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, resolve_session: http_auth.SessionResolver | None = None, **kwargs):
        self._resolve_session = resolve_session
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def parse_request(self):
        if not super().parse_request():
            return False
        # BaseHTTPRequestHandler may reuse this instance for another HTTP request.
        http_auth.bind_request_identity(self, self._resolve_session)
        return True

    def log_request(self, code="-", size="-"):
        # Only failed requests are logged; successful ones carry nothing to act on.
        if isinstance(code, int) and code < 400:
            return
        super().log_request(code, size)

    def do_OPTIONS(self):
        return http_responses._send_options(self)

    def do_HEAD(self):
        return self.do_GET()

    def do_GET(self):
        try:
            return self._do_GET()
        except Exception as exc:
            if not http_responses._is_json_api_path(urlparse(self.path).path):
                raise
            self.log_error("GET %s failed: %r", urlparse(self.path).path, exc)
            return http_responses._serve_exception_json(self, exc)

    def _do_GET(self):
        parsed = urlparse(self.path)

        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "GET", parsed.path, self, parsed, "", phase="public"
        )
        if routed is not ROUTE_NOT_FOUND:
            return routed

        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "GET", parsed.path, self, parsed, "", phase="dual-auth"
        )
        if routed is not ROUTE_NOT_FOUND:
            return routed

        test_access = None
        if parsed.path.startswith("/test/api/"):
            test_access = http_auth._authorize_test_api(self)
            if test_access is None:
                return

        # ── Auth gate ──
        if test_access is None and not http_auth._check_session(self):
            if http_responses._is_json_api_path(parsed.path):
                return http_responses._serve_http_error(self, 401, "Authentication required")
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return

        # ── Protected routes ──
        route_actor = str((test_access or {}).get("actor") or http_auth._get_session_username(self) or "")
        self._test_api_access = test_access
        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "GET", parsed.path, self, parsed, route_actor, phase="protected"
        )
        return routed

    def _handle_get_fallback(self, parsed, route_actor):
        if http_responses._is_json_api_path(parsed.path):
            return http_responses._serve_http_error(self, 404, "API route not found")
        routed = http_resource_navigation.legacy_address(self, parsed, route_actor)
        if routed is not ROUTE_NOT_FOUND:
            return routed
        return super().do_GET()


    def do_POST(self):
        try:
            from management_common.resource.lifecycle import lifecycle_scope

            with lifecycle_scope(self.headers.get("X-Portal-Resource-Lifecycle", ""),
                                 actor=http_auth._get_session_username(self) or ""):
                return Handler._do_POST(self)
        except http_request_body.RequestBodyTooLarge as exc:
            return http_responses._serve_json(self, 413, {"error": str(exc)})
        except http_request_body.InvalidRequestBody as exc:
            return http_responses._serve_json(self, 400, {"error": str(exc)})
        except Exception as exc:
            self.log_error("POST %s failed: %r", urlparse(self.path).path, exc)
            return http_responses._serve_exception_json(self, exc)

    def _do_POST(self):
        parsed = urlparse(self.path)

        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "POST", parsed.path, self, parsed, "", phase="public"
        )
        if routed is not ROUTE_NOT_FOUND:
            return routed

        # Browser session authentication is ambient authority. Enforce its
        # origin contract once before any protected or dual-auth POST route;
        # bearer-only callers remain independent of browser origin headers.
        if http_auth._get_session_username(self) and not http_auth._same_origin_request(self):
            return http_responses._serve_http_error(self, 403, "Request origin is not allowed")

        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "POST", parsed.path, self, parsed, "", phase="dual-auth"
        )
        if routed is not ROUTE_NOT_FOUND:
            return routed

        test_access = None
        if parsed.path.startswith("/test/api/"):
            test_access = http_auth._authorize_test_api(self)
            if test_access is None:
                return

        # ── Auth gate ──
        if test_access is None and not http_auth._check_session(self):
            return http_responses._serve_http_error(self, 401, "Authentication required")

        # ── Protected routes ──
        route_actor = str((test_access or {}).get("actor") or http_auth._get_session_username(self) or "")
        routed = _PORTAL_HTTP_ROUTES.dispatch(
            "POST", parsed.path, self, parsed, route_actor, phase="protected"
        )
        return routed
