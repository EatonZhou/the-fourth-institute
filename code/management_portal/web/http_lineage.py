"""Lineage HTTP routes."""

from urllib.parse import parse_qs

from management_portal.society_service import SocietyServiceUnavailable
from management_portal.web import http_auth, http_overview, http_responses, web_clients


class LineageHttp:
    @staticmethod
    def _param(qs, key):
        return str((qs.get(key) or [""])[0]).strip()

    def get_route(self, operation):
        def route(request, parsed, actor):
            qs = parse_qs(parsed.query)
            try:
                return operation(request, qs, actor)
            except PermissionError as exc:
                return http_responses._serve_json(request, 403, {"error": str(exc)})
            except SocietyServiceUnavailable as exc:
                return http_responses._serve_society_service_unavailable(request, exc)
            except Exception as exc:
                return http_responses._serve_exception_json(request, exc)
        return route

    def status(self, request, qs, actor):
        return http_responses._serve_json(request, 200, http_overview._society_service_status_payload())

    def lineages(self, request, qs, actor):
        return http_responses._serve_json(request, 200, web_clients.lineage_domain.list_lineages(actor))

    def node_message_counts(self, request, qs, actor):
        lineage_id = self._param(qs, "id")
        if not lineage_id:
            return http_responses._serve_json(request, 400, {"error": "Lineage id required"})
        return http_responses._serve_json(request, 200, web_clients.lineage_domain.get_node_message_counts(lineage_id, actor))

    def node_metadata(self, request, qs, actor):
        lineage_id = self._param(qs, "lineage_id")
        resident_id = self._param(qs, "resident_id")
        if not lineage_id or not resident_id:
            return http_responses._serve_json(request, 400, {"error": "Lineage id and resident_id required"})
        return http_responses._serve_json(request, 200, web_clients.lineage_domain.get_lineage_node_metadata(lineage_id, resident_id, actor))

    def routes(self):
        """The Lineage API.

        ``principal_route`` declares a route Users and Residents both call.
        """
        return (
            http_auth._principal_route("GET", "/lineage/api/service-status", self.get_route(self.status), "lineage"),
            http_auth._principal_route("GET", "/lineage/api/lineages", self.get_route(self.lineages), "lineage"),
            http_auth._principal_route("GET", "/lineage/api/node-message-counts", self.get_route(self.node_message_counts), "lineage"),
            http_auth._principal_route("GET", "/lineage/api/node-metadata", self.get_route(self.node_metadata), "lineage"),
        )
