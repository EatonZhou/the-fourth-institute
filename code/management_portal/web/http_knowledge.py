"""Knowledge HTTP endpoints and their request contract."""

from __future__ import annotations

from urllib.parse import parse_qs, parse_qsl, urlencode

import knowledge_board_lan.knowledge_backend as knowledge_backend
from management_portal import resources
from management_portal.resources import (
    knowledge_archive_backend,
    resource_views,
    semantic_search_jobs,
)
from management_portal.resources.errors import ResourceOperationError
from management_portal.web import (
    http_auth,
    http_files,
    http_request_body,
    http_responses,
    knowledge_item_chat_backend,
    web_resources,
)
from management_portal.web.http_routes import RouteDefinition


def _archive_service() -> str:
    """The knowledge archive agent's unit as this installation names it, for a 503 answer."""
    from management_portal.execution.providers.service_units import installation_service_name
    return installation_service_name("knowledge-archive-agent.service")


class KnowledgeHttp:
    def post_route(self, operation, *, file_address=False):
        def route(request, parsed, actor):
            payload = http_request_body._read_request_json(request)
            session_actor = http_auth._get_session_username(request) or ""
            try:
                kb_id = str(payload.get("kb_id") or "").strip()
                if kb_id:
                    web_resources._require_resource(kb_id.partition("/")[0] if file_address else kb_id, session_actor)
                return operation(request, payload, session_actor)
            except knowledge_archive_backend.KnowledgeArchiveServiceUnavailable as exc:
                return http_responses._serve_json(request, 503, {"error": str(exc), "service": _archive_service()})
            except KeyError as exc:
                return http_responses._serve_json(request, 404, {"error": str(exc) or "not found"})
            except PermissionError as exc:
                return http_responses._serve_json(request, 403, {"error": str(exc)})
            except knowledge_backend.KnowledgeVersionConflict as exc:
                return http_responses._serve_json(request, 409, {"error": str(exc),
                    "expected_version": exc.expected_version, "current_version": exc.current_version})
            except ResourceOperationError as exc:
                return http_responses._serve_resource_error(request, exc)
            except ValueError as exc:
                return http_responses._serve_json(request, 400, {"error": str(exc)})
            except Exception as exc:
                return http_responses._serve_exception_json(request, exc)
        return route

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

    def get_api_semantic_searches(self, request, parsed, actor):
        actor = http_auth._get_session_username(request) or ''
        return http_responses._serve_json(request, 200, semantic_search_jobs.list_searches('knowledge', actor))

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

    def get_api_archive_jobs(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        actor = http_auth._get_session_username(request) or ''
        limit = int(str((qs.get('limit') or ['20'])[0]) or 20)
        try:
            return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.list_jobs(actor, limit=limit))
        except knowledge_archive_backend.KnowledgeArchiveServiceUnavailable as exc:
            return http_responses._serve_json(request, 503, {'error': str(exc), 'service': _archive_service()})

    def get_api_archive_job(self, request, parsed, actor):
        qs = parse_qs(parsed.query)
        actor = http_auth._get_session_username(request) or ''
        archive_id = str((qs.get('id') or [''])[0]).strip()
        if not archive_id:
            return http_responses._serve_json(request, 400, {'error': 'archive id required'})
        try:
            return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.get_job(actor, archive_id))
        except knowledge_archive_backend.KnowledgeArchiveServiceUnavailable as exc:
            return http_responses._serve_json(request, 503, {'error': str(exc), 'service': _archive_service()})
        except KeyError:
            return http_responses._serve_json(request, 404, {'error': 'archive job not found'})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def post_detail_save(self, request, payload, actor):
        result = knowledge_backend.save_detail(
            payload, actor, service=resources.get_resource_service(), notify_index=web_resources._notify_resource_index)
        return http_responses._serve_json(request, 200, result)

    def post_detail_delete(self, request, payload, actor):
        result = knowledge_backend.delete_detail(
            str(payload.get("kb_id") or "").strip(), actor, service=resources.get_resource_service())
        return http_responses._serve_json(request, 200, result)

    def post_chat_prepare(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_item_chat_backend.knowledge_item_chat_backend.prepare(
            actor, str(payload.get('kb_id') or ''), str(payload.get('message') or ''),
            purpose=str(payload.get('purpose') or 'send'), project_id=str(payload.get('project_id') or '')))

    def post_search_start(self, request, payload, actor):
        result = semantic_search_jobs.start_search('knowledge', payload, actor)
        web_resources._notify_resource_index(resource_id=str(result.get('search_id') or ''), resource_type='search', kind='created')
        return http_responses._serve_json(request, 200, result)

    def post_search_refresh(self, request, payload, actor):
        result = semantic_search_jobs.refresh_search('knowledge', payload, actor)
        web_resources._notify_resource_index(resource_id=str(result.get('search_id') or ''), resource_type='search', kind='updated')
        return http_responses._serve_json(request, 200, result)

    def post_search_delete(self, request, payload, actor):
        result = semantic_search_jobs.delete_search('knowledge', payload, actor)
        web_resources._notify_resource_index(resource_id=str(result.get('search_id') or ''), resource_type='search', kind='deleted')
        return http_responses._serve_json(request, 200, result)

    def post_archive_create(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.create_job(actor, payload))

    def post_archive_chat(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.send_message(actor, str(payload.get('archive_id') or '').strip(), str(payload.get('content') or ''), message_id=str(payload.get('message_id') or '').strip(), input_media=payload.get('input_media') if isinstance(payload.get('input_media'), list) else []))

    def post_archive_candidates(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.update_candidates(actor, str(payload.get('archive_id') or '').strip(), payload.get('candidates') if isinstance(payload.get('candidates'), list) else []))

    def post_archive_drafts(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.generate_drafts(actor, str(payload.get('archive_id') or '').strip()))

    def post_archive_apply(self, request, payload, actor):
        result = knowledge_archive_backend.apply_and_index(
            actor, str(payload.get('archive_id') or '').strip(),
            payload.get('draft_ids') if isinstance(payload.get('draft_ids'), list) else [],
            notify_index=web_resources._notify_resource_index)
        return http_responses._serve_json(request, 200, result)

    def post_archive_draft_save(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.update_draft_content(actor, str(payload.get('archive_id') or '').strip(), str(payload.get('draft_id') or '').strip(), str(payload.get('content') or '')))

    def post_archive_delete(self, request, payload, actor):
        return http_responses._serve_json(request, 200, knowledge_archive_backend.knowledge_archive_backend.delete_job(actor, str(payload.get('archive_id') or '').strip()))

    def routes(self):
        """The Knowledge pages and API."""
        return (
            RouteDefinition("GET", "/knowledge", self.get_home, "knowledge"),
            RouteDefinition("GET", "/knowledge/", self.get_home, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/index", self.get_api_index, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item", self.get_api_item, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/semantic-searches", self.get_api_semantic_searches, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/graph", self.get_api_graph, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/detail", self.get_api_detail, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-graph", self.get_api_item_graph, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-chat", self.get_api_item_chat, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/item-chat/attachment-image", self.get_api_item_chat_attachment_image, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/archive/jobs", self.get_api_archive_jobs, "knowledge"),
            RouteDefinition("GET", "/knowledge/api/archive/job", self.get_api_archive_job, "knowledge"),
            RouteDefinition("POST", "/knowledge/api/detail/save", self.post_route(self.post_detail_save, file_address=True), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/detail/delete", self.post_route(self.post_detail_delete), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/item-chat/prepare", self.post_route(self.post_chat_prepare), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/semantic-search/start", self.post_route(self.post_search_start), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/semantic-search/refresh", self.post_route(self.post_search_refresh), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/semantic-search/delete", self.post_route(self.post_search_delete), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/create", self.post_route(self.post_archive_create), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/chat", self.post_route(self.post_archive_chat), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/candidates", self.post_route(self.post_archive_candidates), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/drafts", self.post_route(self.post_archive_drafts), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/apply", self.post_route(self.post_archive_apply), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/draft/save", self.post_route(self.post_archive_draft_save), "knowledge"),
            RouteDefinition("POST", "/knowledge/api/archive/delete", self.post_route(self.post_archive_delete), "knowledge"),
        )
