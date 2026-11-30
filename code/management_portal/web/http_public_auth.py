"""Public login and password reset HTTP routes."""

import sys
import time

from management_portal.web import (
    http_auth,
    http_request_body,
    http_responses,
    http_sign_in,
    web_accounts,
)
from management_portal.web.http_routes import RouteDefinition


class PublicAuthHttp:
    def password_reset_request(self, request, parsed, actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        started = time.monotonic()
        generic_message = "如果该邮箱对应有效的 Portal 账户，重置链接已经发送。"
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=4096)
            email = str(payload.get("email") or "").strip()[:255]
            user = web_accounts._password_reset_user(email)
            sent = web_accounts._PORTAL_PASSWORD_RESETS.request(
                username=str(user.get("username") or "") if user else "",
                email=email,
                client_key=http_auth._request_client_key(request),
            )
            if sent and user:
                web_accounts._PORTAL_ACCESS.audit(
                    str(user["username"]), "password_reset_requested",
                    target=str(user["username"]),
                )
        except Exception as exc:
            print(f"Portal password reset request failed: {type(exc).__name__}", file=sys.stderr)
        time.sleep(max(0.0, 0.12 - (time.monotonic() - started)))
        return http_responses._serve_json(request, 202, {"message": generic_message})

    def password_reset_confirm(self, request, parsed, actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=8192)
            new_password = str(payload.get("new_password") or "")
            confirmation = str(payload.get("new_password_confirmation") or "")
            if new_password != confirmation:
                raise ValueError("两次输入的密码不一致。")
            web_accounts._PORTAL_CREDENTIALS.validate_password(new_password)
            username = web_accounts._PORTAL_PASSWORD_RESETS.consume(str(payload.get("token") or ""))
            if username not in web_accounts._load_users() or not web_accounts._portal_user_allowed(username):
                raise PermissionError("Password reset link is invalid or expired.")
            web_accounts._PORTAL_CREDENTIALS.set_password(username, new_password)
            web_accounts._PORTAL_ACCESS.upsert_user(username, actor=username, revoke_sessions=True)
            web_accounts._PORTAL_PASSWORD_RESETS.invalidate_user(username)
            web_accounts._PORTAL_PASSWORD_RESETS.notify_password_changed(
                str(web_accounts._PORTAL_ACCESS.user(username).get("email") or "")
            )
            web_accounts._PORTAL_ACCESS.audit(username, "password_reset_completed", target=username)
            return http_responses._serve_json(request, 200, {"message": "密码已重置，请使用新密码登录。"})
        except PermissionError:
            return http_responses._serve_json(request, 400, {"error": "重置链接无效或已经失效。"})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            print(f"Portal password reset failed: {type(exc).__name__}", file=sys.stderr)
            return http_responses._serve_json(request, 500, {"error": "暂时无法重置密码，请稍后重试。"})

    def login(self, request, parsed, actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        form = http_request_body._read_bounded_form_object(request)
        username = form.get("username", "").strip()
        password = form.get("password", "")
        if web_accounts._verify_credentials(username, password) and web_accounts._portal_user_allowed(username):
            try:
                requires_two_factor = web_accounts._PORTAL_TWO_FACTOR.enabled(username)
            except RuntimeError as exc:
                print(f"Portal two-factor state error: {exc}", file=sys.stderr)
                return http_responses._send_empty(request, 503)
            if requires_two_factor:
                challenge_token = http_sign_in._start_login_challenge(username)
                request.send_response(302)
                http_sign_in._set_login_challenge_cookie(request, challenge_token)
                request.send_header("Location", "/login/verify")
                request.end_headers()
                return
            token = web_accounts._issue_session_token(username)
            request.send_response(302)
            http_auth._set_session_cookie(request, token)
            request.send_header("Location", "/")
            request.end_headers()
        else:
            request.send_response(302)
            request.send_header("Location", "/login?error=1")
            request.end_headers()

    def login_verify(self, request, parsed, actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        form = http_request_body._read_bounded_form_object(request)
        challenge_token = http_auth._request_cookie(request, http_sign_in._LOGIN_CHALLENGE_COOKIE)
        try:
            verified = http_sign_in._verify_login_challenge(challenge_token, form.get("code", ""))
        except RuntimeError as exc:
            print(f"Portal two-factor verification error: {exc}", file=sys.stderr)
            return http_responses._send_empty(request, 503)
        if verified and web_accounts._portal_user_allowed(verified[0]):
            username, factor = verified
            token = web_accounts._issue_session_token(username)
            web_accounts._PORTAL_ACCESS.audit(
                username, "two_factor_login_succeeded", target=username,
                details={"factor": factor},
            )
            request.send_response(302)
            http_auth._set_session_cookie(request, token)
            http_sign_in._clear_login_challenge_cookie(request)
            request.send_header("Location", "/")
            request.end_headers()
            return
        request.send_response(302)
        if not http_sign_in._login_challenge_username(challenge_token):
            http_sign_in._clear_login_challenge_cookie(request)
            request.send_header("Location", "/login?error=1")
        else:
            request.send_header("Location", "/login/verify?error=1")
        request.end_headers()

    def routes(self):
        """Signing in and resetting a password."""
        return (
            RouteDefinition("POST", "/api/auth/password-reset/request", self.password_reset_request, "portal-public-post", phase="public"),
            RouteDefinition("POST", "/api/auth/password-reset/confirm", self.password_reset_confirm, "portal-public-post", phase="public"),
            RouteDefinition("POST", "/login", self.login, "portal-public-post", phase="public"),
            RouteDefinition("POST", "/login/verify", self.login_verify, "portal-public-post", phase="public"),
        )
