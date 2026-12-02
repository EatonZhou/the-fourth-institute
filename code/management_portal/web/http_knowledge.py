"""Knowledge HTTP endpoints and their request contract."""

from __future__ import annotations

from urllib.parse import parse_qs, parse_qsl, urlencode

import knowledge_board_lan.knowledge_backend as knowledge_backend
from management_portal import resources
from management_portal.resources import resource_views
from management_portal.web import (
    http_auth,
    http_files,
    http_responses,
    knowledge_item_chat_backend,
    web_resources,
)
from management_portal.web.http_routes import RouteDefinition


class KnowledgeHttp:
    def get_home(self, request, parsed, actor):
        query = parse_qsl(parsed.query, keep_blank_values=True)
        requested_type = next((str(value).strip() for key, value in query if key == 'type'), '')
        category = requested_type if requested_type in {'skill', 'experiment'} else 'knowledge'
        if category != 'knowledge':
            query = [(key, value) for key, value in query if key != 'type']
        location = f'/resource/{category}'
        if query:
            location += f'?{urlencode(query)}'
        request.send_response(302)
        request.send_header('Location', location)
        request.end_headers()
        return

    def get_api_index(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        active_only = str(qs.get('active_only', ['1'])[0]).strip() != '0'
        resource_surface = str(qs.get('surface', [''])[0]).strip()
        semantic_id = str(qs.get('semantic', [''])[0]).strip()
        offset = int(str(qs.get('offset', ['0'])[0]) or 0)
        raw_limit = str(qs.get('limit', [''])[0]).strip()
        limit = int(raw_limit) if raw_limit else None
        refresh = str(qs.get('refresh', [''])[0]).strip().lower() in {'1', 'true', 'yes', 'on'}
        try:
            wait_seconds = float(str(qs.get('wait', ['0'])[0]) or 0)
        except ValueError:
            wait_seconds = 0
        try:
            index = resource_views.knowledge_index(active_only=active_only, semantic_search_id=semantic_id, offset=offset, limit=limit, refresh=refresh, wait_seconds=wait_seconds, excluded_resource_types=('skill', 'experiment') if resource_surface == 'resource-knowledge' else (), actor=http_auth._get_session_username(request) or '', service=resources.get_resource_service())
        except KeyError:
            return http_responses._serve_json(request, 404, {'error': 'semantic search not found'})
        return http_responses._serve_json(request, 200, index)

    def get_api_item(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        kb_id = str(qs.get('kb_id', [''])[0]).strip()
        try:
            resource_service = resources.get_resource_service()
            resource_type = resource_service.validate_id(kb_id).resource_type
            if resource_type == 'article':
                web_resources._require_resource(kb_id, http_auth._get_session_username(request) or '')
                item = knowledge_backend.resolve_item_record(kb_id, active_only=False)
                return http_responses._serve_json(request, 200, knowledge_backend.public_item_record(item))
            return http_responses._serve_json(request, 200, resource_views.knowledge_item(kb_id, service=resource_service, actor=http_auth._get_session_username(request) or ''))
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {'error': str(exc) or 'knowledge item not found'})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})

    def get_api_graph(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        refresh = str(qs.get('refresh', [''])[0]).strip().lower() in {'1', 'true', 'yes', 'on'}
        try:
            return http_responses._serve_json(request, 200, web_resources._filter_resource_graph(knowledge_backend.build_knowledge_graph(refresh=refresh, actor=http_auth._get_session_username(request) or ''), http_auth._get_session_username(request) or ''))
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def get_api_detail(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        address = str((qs.get('kb_id') or [''])[0]).strip()
        if not address:
            return http_responses._serve_json(request, 400, {'error': 'knowledge address required'})
        try:
            return http_responses._serve_json(request, 200, resource_views.knowledge_detail(address, service=resources.get_resource_service(), actor=http_auth._get_session_username(request) or ''))
        except Exception as exc:
            return http_responses._serve_resource_error(request, exc)

    def get_api_item_graph(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        kb_id = str(qs.get('kb_id', [''])[0]).strip()
        if not kb_id:
            return http_responses._serve_json(request, 400, {'error': 'kb_id required'})
        try:
            web_resources._require_resource(kb_id, http_auth._get_session_username(request) or '')
            return http_responses._serve_json(request, 200, web_resources._filter_resource_graph(knowledge_backend.build_item_graph(kb_id, actor=http_auth._get_session_username(request) or ''), http_auth._get_session_username(request) or ''))
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {'error': str(exc) or 'knowledge item not found'})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def get_api_item_chat(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        kb_id = str(qs.get('kb_id', [''])[0]).strip()
        if not kb_id:
            return http_responses._serve_json(request, 400, {'error': 'kb_id required'})
        actor = http_auth._get_session_username(request) or ''
        try:
            web_resources._require_resource(kb_id, actor)
            return http_responses._serve_json(request, 200, knowledge_item_chat_backend.knowledge_item_chat_backend.get_state(
                actor, kb_id, project_id=str(qs.get('project_id', [''])[0]).strip()))
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {'error': str(exc) or 'knowledge item not found'})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def get_api_item_chat_attachment_image(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        raw_path = str(qs.get('path', [''])[0]).strip()
        try:
            media_path, content_type = knowledge_item_chat_backend.knowledge_item_chat_backend.resolve_attachment_image(raw_path, http_auth._get_session_username(request) or '')
            return http_files._serve_media_file(request, media_path, content_type)
        except FileNotFoundError:
            return http_responses._send_empty(request, 404)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def routes(self):
        """The Knowledge pages and API."""
        return (
            RouteDefinition("GET", "/knowledge", self.get_home, "knowledge"),
            RouteDefinition("GET", "/knowledge/", self.get_home, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/index", self.get_api_index, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item", self.get_api_item, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/graph", self.get_api_graph, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/detail", self.get_api_detail, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-graph", self.get_api_item_graph, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-chat", self.get_api_item_chat, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-chat/attachment-image", self.get_api_item_chat_attachment_image, "knowledge"),
        )
