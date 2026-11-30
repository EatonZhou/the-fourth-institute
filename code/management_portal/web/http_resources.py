"""HTTP routes for the Resource catalog, content and indexing."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote

from management_portal import resources
from management_portal.resources import semantic_search_jobs
from management_portal.resources.content_payload import resolved_media_type
from management_portal.society_service import SocietyServiceUnavailable
from management_portal.web import (
    frontend_assets,
    http_auth,
    http_documents,
    http_files,
    http_overview,
    http_request_body,
    http_responses,
    web_resources,
)
from management_portal.web.http_routes import RouteDefinition


class ResourceHttp:
    def semantic_searches(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        resource_scope = str((qs.get('resource_scope') or [''])[0]).strip()
        actor = actor or ''
        try:
            return http_responses._serve_json(request, 200, semantic_search_jobs.list_searches(semantic_search_jobs.resource_scope(resource_scope), actor))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def service_status(self, request, parsed, actor):
        return http_responses._serve_json(request, 200, http_overview._resource_service_status_payload())

    def index_query(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        values = lambda key: [part.strip() for raw in qs.get(key) or [] for part in str(raw).split(',') if part.strip()]
        try:
            limit = int(str((qs.get('limit') or ['50'])[0]) or 50)
            offset = int(str((qs.get('offset') or ['0'])[0]) or 0)
            include_attributes = str((qs.get('include_attributes') or [''])[0]).strip().lower() in {'1', 'true', 'yes', 'on'}
            attribute_filters = {key.removeprefix('attribute.'): values(key) for key in qs if key.startswith('attribute.') and key.removeprefix('attribute.')}
            return http_responses._serve_json(request, 200, resources.get_resource_service().query(actor=actor or '', q=str((qs.get('q') or [''])[0]), resource_types=values('resource_type') + values('type'), facets=values('facet'), projects=values('project'), statuses=values('status'), attribute_filters=attribute_filters, limit=limit, offset=offset, include_attributes=include_attributes))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def index_suggest(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        try:
            limit = min(int(str((qs.get('limit') or ['30'])[0]) or 30), 100)
            return http_responses._serve_json(request, 200, resources.get_resource_service().suggest(
                actor=actor or '', q=str((qs.get('q') or [''])[0]), limit=limit,
                resource_type=str((qs.get('resource_type') or [''])[0]).strip(),
            ))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def index_status(self, request, parsed, actor):
        try:
            return http_responses._serve_json(request, 200, resources.get_resource_service().status())
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def index_detail(self, request, parsed, actor, params):
        resource_id = unquote(params['resource_id']).strip()
        if not resource_id or '/' in resource_id:
            return http_responses._serve_json(request, 400, {'error': 'resource_id required'})
        try:
            return http_responses._serve_json(request, 200, resources.get_resource_service().get(resource_id, actor=actor or ''))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def capabilities(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        resource_type = str((qs.get('resource_type') or [''])[0]).strip()
        if not resource_type:
            return http_responses._serve_json(request, 400, {'error': 'resource_type required'})
        try:
            return http_responses._serve_json(request, 200, resources.get_resource_service().capabilities(resource_type))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def resolve(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        address = str((qs.get('address') or [''])[0]).strip()
        actor = actor or ''
        if not address:
            return http_responses._serve_json(request, 400, {'error': 'address required'})
        try:
            return http_responses._serve_json(request, 200, resources.get_resource_service().resolve(address, actor=actor))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def reference(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        address = str((qs.get('address') or [''])[0]).strip()
        actor = actor or ''
        if not address:
            return http_responses._serve_json(request, 400, {'error': 'address required'})
        try:
            return http_responses._serve_json(request, 200, web_resources._resource_reference_payload(address, actor))
        except SocietyServiceUnavailable as exc:
            return http_responses._serve_society_service_unavailable(request, exc)
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def favorites(self, request, parsed, actor):
        from management_portal.resources import resource_favorites
        try:
            return http_responses._serve_json(request, 200, resource_favorites.list_favorites(actor, web_resources._resource_reference_payload))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def favorite(self, request, parsed, actor):
        from management_portal.resources import resource_favorites
        try:
            payload = http_request_body._read_request_json(request)
            return http_responses._serve_json(request, 200, resource_favorites.set_favorite(
                actor, payload.get('address'), payload.get('favorite'), web_resources._resource_reference_payload,
            ))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def content(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        address = str((qs.get('address') or [''])[0]).strip()
        download = str((qs.get('download') or [''])[0]).strip().lower() in {'1', 'true', 'yes', 'on'}
        actor = actor or ''
        if not address:
            return http_responses._serve_json(request, 400, {'error': 'address required'})
        try:
            resource_service = resources.get_resource_service()
            if not download and (qs.get('preview') or [''])[0] == 'pdf':
                from ..resources.office_preview import resource_pdf
                converted = resource_pdf(resource_service, address, actor=actor, fallback_filename=address)
                return http_files._serve_media_file(request, converted, 'application/pdf')
            opened = resource_service.open_content(address, actor=actor)
            if isinstance(opened, tuple):
                data, content_type, content_resolution = opened
                content_resolution = content_resolution if isinstance(content_resolution, dict) else {}
                headers = None
                if download:
                    headers = {'Content-Disposition': http_files._download_content_disposition(content_resolution.get('filename') or address)}
                return http_documents._serve_bytes(request, 200, data, content_type, extra_headers=headers)
            resolved = opened
            resolved_path = Path(str(resolved.get('resolved_path') or ''))
            provider_type = resolved_media_type(resolved, fallback='application/octet-stream')
            if resolved_path.is_file():
                if download:
                    return http_files._serve_download_file(request, resolved_path)
                return http_files._serve_media_file(request, resolved_path, provider_type)
            if resolved.get('target_kind') == 'file' and type(resolved.get('content_size')) is int and (type(resolved.get('content_mtime_ns')) is int) and callable(getattr(resource_service, 'read_content_range', None)):
                return http_files._serve_authorized_resource_file(request, resource_service=resource_service, address=address, actor=actor, resolved=resolved, content_type=provider_type, download=download)
            raise ValueError('ResourceService returned an unsupported content plan')
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def knowledge_page(self, request, parsed, actor):
        return http_documents._serve_authenticated_document(request, 200, http_documents._prepare_knowledge_html())

    def skill_page(self, request, parsed, actor, resource_category):
        qs = parse_qs(parsed.query)
        item_id = str((qs.get('item') or [''])[0]).strip()
        embedded_detail = str((qs.get('embedded') or [''])[0]).strip() == '1'
        if item_id and embedded_detail:
            return http_documents._serve_authenticated_document(request, 200, http_documents._prepare_knowledge_html(resource_category=resource_category, hide_detail_graph=resource_category == 'article'))
        return http_documents._serve_authenticated_document(request, 200, frontend_assets.catalog().template('resource_catalog.html').read_bytes())

    def device_page(self, request, parsed, actor):
        return self.catalog_page(request, parsed, actor)

    def catalog_page(self, request, parsed, actor):
        return http_documents._serve_authenticated_document(request, 200, frontend_assets.catalog().template('resource_catalog.html').read_bytes())

    def semantic_search(self, request, parsed, actor, operation):
        payload = http_request_body._read_request_json(request)
        actor = actor or ''
        try:
            scope = semantic_search_jobs.resource_scope(payload.get('resource_scope'))
            if operation == 'start':
                result = semantic_search_jobs.start_search(scope, payload, actor)
                kind = 'created'
            elif operation == 'refresh':
                result = semantic_search_jobs.refresh_search(scope, payload, actor)
                kind = 'updated'
            else:
                result = semantic_search_jobs.delete_search(scope, payload, actor)
                kind = 'deleted'
            web_resources._notify_resource_index(resource_id=str(result.get('search_id') or ''), resource_type='search', kind=kind)
            return http_responses._serve_json(request, 200, result)
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {'error': str(exc) or 'semantic search not found'})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def index_refresh(self, request, _parsed, actor):
        payload = http_request_body._read_request_json(request)
        raw_adapters = payload.get('adapters')
        if isinstance(raw_adapters, str):
            adapters = [value.strip() for value in raw_adapters.split(',') if value.strip()]
        elif isinstance(raw_adapters, list):
            adapters = [str(value).strip() for value in raw_adapters if str(value).strip()]
        else:
            adapters = []
        try:
            return http_responses._serve_json(request, 202, resources.get_resource_service().refresh(adapters=adapters, path=str(payload.get('path') or '').strip(), wait=bool(payload.get('wait')), timeout=float(payload.get('timeout') or 180)))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def routes(self):
        """The resource catalog, index and content API and the resource pages.

        ``principal_route`` declares a route Users and Residents both call.
        """
        return (
            http_auth._principal_route("GET", "/api/resource-semantic-searches", self.semantic_searches, "portal-catalog-get"),
            http_auth._principal_route("GET", "/resource/api/service-status", self.service_status, "portal-catalog-get"),
            http_auth._principal_route("GET", "/api/resource-index/query", self.index_query, "portal-catalog-get"),
            http_auth._principal_route("GET", "/api/resource-index/suggest", self.index_suggest, "portal-catalog-get"),
            http_auth._principal_route("GET", "/api/resource-index/status", self.index_status, "portal-catalog-get"),
            http_auth._principal_route("GET", "/api/resource-index/resources/{resource_id}", self.index_detail, "portal-resource-index", match="template"),
            http_auth._principal_route("GET", "/api/resources/capabilities", self.capabilities, "portal-resources"),
            http_auth._principal_route("GET", "/api/resources/resolve", self.resolve, "portal-resources"),
            http_auth._principal_route("GET", "/api/resources/reference", self.reference, "portal-resources"),
            http_auth._principal_route("GET", "/api/resources/favorites", self.favorites, "portal-resources"),
            http_auth._principal_route("POST", "/api/resources/favorites", self.favorite, "portal-resources-post"),
            http_auth._principal_route("GET", "/api/resources/content", self.content, "portal-resources"),
            RouteDefinition("GET", "/resource/knowledge", self.knowledge_page, "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/knowledge/", self.knowledge_page, "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/skill", (lambda request, parsed, actor: self.skill_page(request, parsed, actor, resource_category="skill")), "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/skill/", (lambda request, parsed, actor: self.skill_page(request, parsed, actor, resource_category="skill")), "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/experiment", (lambda request, parsed, actor: self.skill_page(request, parsed, actor, resource_category="experiment")), "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/experiment/", (lambda request, parsed, actor: self.skill_page(request, parsed, actor, resource_category="experiment")), "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/device", self.device_page, "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/device/", self.device_page, "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/tool", self.catalog_page, "portal-pages-get", page=True),
            RouteDefinition("GET", "/resource/tool/", self.catalog_page, "portal-pages-get", page=True),
            http_auth._principal_route("POST", "/api/resource-semantic-search/start", (lambda request, parsed, actor: self.semantic_search(request, parsed, actor, operation="start")), "portal-terminal-post"),
            http_auth._principal_route("POST", "/api/resource-semantic-search/refresh", (lambda request, parsed, actor: self.semantic_search(request, parsed, actor, operation="refresh")), "portal-terminal-post"),
            http_auth._principal_route("POST", "/api/resource-semantic-search/delete", (lambda request, parsed, actor: self.semantic_search(request, parsed, actor, operation="delete")), "portal-terminal-post"),
            http_auth._principal_route("POST", "/api/resource-index/refresh", self.index_refresh, "portal-resources-post"),
        )
