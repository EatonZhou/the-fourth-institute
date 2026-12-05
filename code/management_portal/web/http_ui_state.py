"""HTTP request handling for UI association routes."""

from __future__ import annotations
import logging
from management_portal.identity import presentation_store as portal_ui_state

from urllib.parse import parse_qs

from management_portal.web import (
    http_auth,
    http_request_body,
    http_responses,
)
from management_portal.web.http_routes import RouteDefinition


class UiStateHttp:
    def _store(self):
        return portal_ui_state.get_portal_ui_state_store()

    def list_associations(self, request, parsed, actor):
        namespace = str((parse_qs(parsed.query).get("namespace") or [""])[0]).strip()
        try:
            store = self._store()
        except Exception as error:
            logging.getLogger(__name__).warning("list_associations failed (%s)", type(error).__name__)
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        return http_responses._serve_json(
            request, 200, {"namespace": namespace, "items": store.list(actor, namespace)}
        )

    def put(self, request, _parsed, actor):
        payload = http_request_body._read_request_json(request)
        portal_ui_state.require_mutable_namespace(payload.get('namespace'))
        try:
            store = self._store()
        except Exception as error:
            logging.getLogger(__name__).warning("put failed (%s)", type(error).__name__)
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        association = store.put(actor, payload.get("namespace"), payload.get("key"), payload.get("value"))
        return http_responses._serve_json(request, 200, {"association": association})

    def remove(self, request, _parsed, actor):
        payload = http_request_body._read_request_json(request)
        portal_ui_state.require_mutable_namespace(payload.get('namespace'))
        try:
            store = self._store()
        except Exception as error:
            logging.getLogger(__name__).warning("remove failed (%s)", type(error).__name__)
            return http_responses._serve_json(request, 500, {"error": "UI association storage is unavailable."})
        removed = store.remove(actor, payload.get("namespace"), payload.get("key"))
        return http_responses._serve_json(request, 200, {"removed": removed})

    def routes(self):
        """The UI association API.

        ``principal_route`` declares a route Users and Residents both call.
        """
        return (
            http_auth._principal_route("GET", "/api/ui-state/associations", self.list_associations, "portal-ui-state"),
            http_auth._principal_route("POST", "/api/ui-state/associations/put", self.put, "portal-ui-state"),
            http_auth._principal_route("POST", "/api/ui-state/associations/remove", self.remove, "portal-ui-state"),
        )
