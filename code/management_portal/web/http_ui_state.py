"""HTTP request handling for UI association routes."""

from __future__ import annotations

from urllib.parse import parse_qs

from management_portal.web import (
    http_auth,
    http_request_body,
    http_responses,
    portal_ui_state,
)
from management_portal.web.http_routes import RouteDefinition


class UiStateHttp:
    def _store(self):
        return portal_ui_state.get_portal_ui_state_store()

    def list_associations(self, request, parsed, actor):
        namespace = str((parse_qs(parsed.query).get("namespace") or [""])[0]).strip()
        try:
            store = self._store()
        except Exception:
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        return http_responses._serve_json(
            request, 200, {"namespace": namespace, "items": store.list(actor, namespace)}
        )

    def put(self, request, _parsed, actor):
        payload = http_request_body._read_request_json(request)
        self._check_mutable_namespace(payload.get('namespace'))
        try:
            store = self._store()
        except Exception:
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        association = store.put(actor, payload.get("namespace"), payload.get("key"), payload.get("value"))
        return http_responses._serve_json(request, 200, {"association": association})

    def remove(self, request, _parsed, actor):
        payload = http_request_body._read_request_json(request)
        self._check_mutable_namespace(payload.get('namespace'))
        try:
            store = self._store()
        except Exception:
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        removed = store.remove(actor, payload.get("namespace"), payload.get("key"))
        return http_responses._serve_json(request, 200, {"removed": removed})

    @staticmethod
    def _check_mutable_namespace(namespace):
        if str(namespace or '').strip() == 'paper.conversations':
            raise PermissionError('Paper conversation references require the controlled migration API')

    def routes(self):
        """The UI association API.

        ``principal_route`` declares a route Users and Residents both call.
        """
        return (
            http_auth._principal_route("GET", "/api/ui-state/associations", self.list_associations, "portal-ui-state"),
            http_auth._principal_route("POST", "/api/ui-state/associations/put", self.put, "portal-ui-state"),
            http_auth._principal_route("POST", "/api/ui-state/associations/remove", self.remove, "portal-ui-state"),
        )
