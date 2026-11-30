"""Public Portal pages and the generated resource-route script."""

from __future__ import annotations

from urllib.parse import parse_qs

from management_portal.web.http_routes import RouteDefinition
from management_portal.web import frontend_assets


class PublicPagesHttp:
    def __init__(self, *, root, check_session, serve_bytes, prepare_login, prepare_verify, request_cookie,
                 challenge_cookie, challenge_username, clear_challenge,
                 route_script):
        self.root = frontend_assets.ROOT if root == frontend_assets.ROOT / "web" else root
        self.check_session = check_session
        self.serve_bytes = serve_bytes
        self.prepare_login = prepare_login
        self.prepare_verify = prepare_verify
        self.request_cookie = request_cookie
        self.challenge_cookie = challenge_cookie
        self.challenge_username = challenge_username
        self.clear_challenge = clear_challenge
        self.route_script = route_script

    @staticmethod
    def _redirect(request, location):
        request.send_response(302)
        request.send_header("Location", location)
        request.end_headers()

    def login(self, request, parsed, _actor):
        if self.check_session(request):
            return self._redirect(request, "/")
        return self.serve_bytes(request, 200, self.prepare_login("error" in parse_qs(parsed.query)), "text/html; charset=utf-8")

    def login_verify(self, request, parsed, _actor):
        if self.check_session(request):
            return self._redirect(request, "/")
        token = self.request_cookie(request, self.challenge_cookie)
        if not self.challenge_username(token):
            request.send_response(302)
            self.clear_challenge(request)
            request.send_header("Location", "/login")
            request.end_headers()
            return
        return self.serve_bytes(request, 200, self.prepare_verify("error" in parse_qs(parsed.query)), "text/html; charset=utf-8")

    def forgot_password(self, request, _parsed, _actor):
        return self.serve_bytes(request, 200, frontend_assets.catalog(self.root).template("forgot_password.html").read_bytes(),
                                "text/html; charset=utf-8", extra_headers={"Referrer-Policy": "no-referrer"})

    def reset_password(self, request, _parsed, _actor):
        return self.serve_bytes(request, 200, frontend_assets.catalog(self.root).template("reset_password.html").read_bytes(),
                                "text/html; charset=utf-8", extra_headers={"Referrer-Policy": "no-referrer"})

    def resource_routes(self, request, _parsed, _actor):
        return self.serve_bytes(request, 200, self.route_script(), "text/javascript; charset=utf-8")

    def routes(self):
        """The sign-in pages and generated resource-route script."""
        return (
            RouteDefinition("GET", "/forgot-password", self.forgot_password, "portal-public-get", phase="public"),
            RouteDefinition("GET", "/login", self.login, "portal-public-get", phase="public"),
            RouteDefinition("GET", "/login/verify", self.login_verify, "portal-public-get", phase="public"),
            RouteDefinition("GET", "/reset-password", self.reset_password, "portal-public-get", phase="public"),
            RouteDefinition("GET", "/static/portal_resource_routes.js", self.resource_routes, "portal-public-get", phase="public"),
        )
