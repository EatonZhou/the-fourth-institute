"""Authenticated account security and avatar HTTP routes."""

from __future__ import annotations

import sys
from urllib.parse import parse_qs

from management_portal.web import (
    http_auth,
    http_documents,
    http_request_body,
    http_responses,
    http_sign_in,
    web_accounts,
)
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.views import account_avatars


class AccountHttp:
    @property
    def access(self):
        return web_accounts._PORTAL_ACCESS

    @property
    def two_factor(self):
        return web_accounts._PORTAL_TWO_FACTOR

    @property
    def passkeys(self):
        return web_accounts._PORTAL_PASSKEYS

    def avatar_get(self, request, parsed, actor):
        try:
            if parsed.path.endswith("/image"):
                query = parse_qs(parsed.query)
                owners = set(query) - {"v"}
                if "v" not in query or len(owners) != 1 or any(len(values) != 1 for values in query.values()):
                    raise ValueError("Invalid avatar address")
                field = owners.pop()
                image = account_avatars.image(field, query[field][0], query["v"][0])
                # The address names the image by its content hash, so it never changes.
                return http_documents._serve_bytes(
                    request, 200, image, "image/png",
                    cache_control="private, max-age=31536000, immutable",
                    extra_headers={"X-Content-Type-Options": "nosniff"},
                )
            query = parse_qs(parsed.query, keep_blank_values=True)
            if not query:
                payload = account_avatars.settings(actor)
            else:
                if len(query) != 1 or any(len(values) != 1 for values in query.values()):
                    raise ValueError("Specify one avatar principal")
                (field, (target,)), = query.items()
                if field == "principal":
                    payload = account_avatars.principal(target)
                elif field in {"lineage", "project"}:
                    payload = account_avatars.scope(field, target)
                else:
                    raise ValueError("Specify one avatar principal")
            return http_responses._serve_json(request, 200, payload)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except FileNotFoundError as exc:
            return http_responses._serve_json(request, 404, {"error": str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})

    def security_get(self, request, parsed, actor):
        return http_responses._serve_json(request, 200, {'two_factor': self.two_factor.status(actor), 'passkeys': self.passkeys.status(actor)})

    def public_passkey_options(self, request, _parsed, _actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        try:
            rp_id, origin = http_auth._passkey_request_context(request)
            result = self.passkeys.begin_authentication(rp_id=rp_id, origin=origin)
            return http_responses._serve_json(request, 200, result)
        except (PermissionError, ValueError) as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal Passkey authentication setup error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 500, {'error': 'Unable to start Passkey authentication.'})

    def public_passkey_verify(self, request, _parsed, _actor):
        if not http_auth._same_origin_request(request):
            return http_responses._send_empty(request, 403)
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=131_072)
            username = self.passkeys.finish_authentication(
                ceremony_token=str(payload.get('ceremony_token') or ''),
                credential=payload.get('credential') or {},
            )
            if not web_accounts._portal_user_allowed(username):
                raise PermissionError('Passkey authentication failed.')
            token = web_accounts._issue_session_token(username)
            self.access.audit(username, 'passkey_login_succeeded', target=username)
            return http_responses._serve_json(
                request, 200, {'authenticated': True, 'username': username},
                extra_headers={'Set-Cookie': http_auth._session_cookie_value(token, secure=http_auth._request_is_https(request))},
            )
        except (PermissionError, ValueError):
            return http_responses._serve_json(request, 403, {'error': 'Passkey authentication failed.'})
        except Exception as exc:
            print(f'Portal Passkey authentication error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 403, {'error': 'Passkey authentication failed.'})

    def password_post(self, request, parsed, actor):
        actor = actor or ''
        try:
            result = web_accounts._change_portal_password(actor, http_request_body._read_bounded_json_object(request, max_bytes=16384))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)
        token = web_accounts._issue_session_token(actor)
        return http_responses._serve_json(request, 200, result, extra_headers={'Set-Cookie': http_auth._session_cookie_value(token, secure=http_auth._request_is_https(request))})

    def passkey_options_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            web_accounts._require_account_reauthentication(actor, payload)
            rp_id, origin = http_auth._passkey_request_context(request)
            access = self.access.user(actor)
            result = self.passkeys.begin_registration(actor, display_name=str(access.get('display_name') or actor), rp_id=rp_id, origin=origin)
            self.access.audit(actor, 'passkey_registration_started', target=actor)
            return http_responses._serve_json(request, 200, result)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal Passkey registration setup error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 500, {'error': 'Unable to start Passkey registration.'})

    def passkey_verify_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=131072)
            credential = self.passkeys.finish_registration(actor, ceremony_token=str(payload.get('ceremony_token') or ''), credential=payload.get('credential') or {}, name=str(payload.get('name') or ''))
            self.access.audit(actor, 'passkey_registered', target=actor, details={'credential_id': credential['credential_id']})
            return http_responses._serve_json(request, 200, {'credential': credential})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal Passkey registration error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 400, {'error': 'Unable to register this Passkey.'})

    def passkey_delete_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            credential_id = str(payload.get('credential_id') or '').strip()
            if not credential_id:
                raise ValueError('Passkey credential is required.')
            if not self.passkeys.delete_credential(actor, credential_id):
                raise KeyError('Passkey not found.')
            self.access.audit(actor, 'passkey_deleted', target=actor, details={'credential_id': credential_id})
            return http_responses._serve_json(request, 200, {'deleted': True})
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {'error': str(exc.args[0])})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal Passkey deletion error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 500, {'error': 'Unable to delete this Passkey.'})

    def two_factor_setup_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            if self.two_factor.enabled(actor):
                raise ValueError('Two-factor authentication is already enabled.')
            web_accounts._require_account_reauthentication(actor, payload)
            result = http_sign_in._begin_two_factor_setup(actor)
            self.access.audit(actor, 'two_factor_setup_started', target=actor)
            return http_responses._serve_json(request, 200, result)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal two-factor setup error: {exc}', file=sys.stderr)
            return http_responses._serve_json(request, 500, {'error': 'Unable to start two-factor setup.'})

    def two_factor_confirm_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            recovery_codes = http_sign_in._confirm_two_factor_setup(actor, str(payload.get('setup_token') or ''), str(payload.get('code') or ''))
            user = self.access.upsert_user(actor, actor=actor, revoke_sessions=True)
            self.access.audit(actor, 'two_factor_enabled', target=actor)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except (RuntimeError, ValueError) as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        token = web_accounts._issue_session_token(actor)
        return http_responses._serve_json(request, 200, {'enabled': True, 'recovery_codes': recovery_codes, 'session_version': user['session_version']}, extra_headers={'Set-Cookie': http_auth._session_cookie_value(token, secure=http_auth._request_is_https(request))})

    def two_factor_recovery_codes_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            web_accounts._require_account_reauthentication(actor, payload)
            recovery_codes = self.two_factor.regenerate_recovery_codes(actor)
            from ..permission_system.access.user_enrollment import revoke_user_tokens
            revoke_user_tokens(actor)
            self.access.audit(actor, 'two_factor_recovery_codes_regenerated', target=actor)
            return http_responses._serve_json(request, 200, {'recovery_codes': recovery_codes})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except (RuntimeError, ValueError) as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})

    def two_factor_disable_post(self, request, parsed, actor):
        try:
            payload = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            web_accounts._require_account_reauthentication(actor, payload)
            if not self.two_factor.disable(actor):
                raise ValueError('Two-factor authentication is not enabled.')
            user = self.access.upsert_user(actor, actor=actor, revoke_sessions=True)
            self.access.audit(actor, 'two_factor_disabled', target=actor)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except (RuntimeError, ValueError) as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        token = web_accounts._issue_session_token(actor)
        return http_responses._serve_json(request, 200, {'enabled': False, 'session_version': user['session_version']}, extra_headers={'Set-Cookie': http_auth._session_cookie_value(token, secure=http_auth._request_is_https(request))})

    def routes(self):
        """The account API: avatar, security, password, passkeys and the authenticator.

        ``principal_route`` declares a route Users and Residents both call.
        """
        return (
            http_auth._principal_route("GET", "/api/account/avatar", self.avatar_get, "portal-portal-get"),
            http_auth._principal_route("GET", "/api/account/avatar/image", self.avatar_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/account/security", self.security_get, "portal-portal-get"),
            RouteDefinition("POST", "/api/auth/passkeys/options", self.public_passkey_options, "portal-public-post", phase="public"),
            RouteDefinition("POST", "/api/auth/passkeys/verify", self.public_passkey_verify, "portal-public-post", phase="public"),
            RouteDefinition("POST", "/api/account/password", self.password_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/passkeys/registration/options", self.passkey_options_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/passkeys/registration/verify", self.passkey_verify_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/passkeys/delete", self.passkey_delete_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/two-factor/setup", self.two_factor_setup_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/two-factor/confirm", self.two_factor_confirm_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/two-factor/recovery-codes", self.two_factor_recovery_codes_post, "portal-account-post"),
            RouteDefinition("POST", "/api/account/two-factor/disable", self.two_factor_disable_post, "portal-account-post"),
        )
