"""Test Lab catalog, source, demo, and execution HTTP routes."""

import logging
from pathlib import Path
from urllib.parse import parse_qs

from management_common.distribution.features import included
from management_common.operation.errors import OperationError
from management_portal.web import http_documents, http_request_body, http_responses, http_static_files
from management_portal.web.http_errors import failure_frames
from management_portal.web.http_routes import RouteDefinition
from management_portal.features.test_framework import api as test_framework_api
from management_portal.features.test_framework import live_adapter as test_live_adapter

# The Test page scripts live with the framework, not in management_portal/static.
PAGE_ROOT = Path(__file__).resolve().parent / "page"
PAGE_ASSETS = (
    "test_live_adapter.js", "test_page.css", "test_page.js", "test_page_case.js", "test_page_catalog.js",
    "test_page_core.js", "test_page_overview.js", "test_page_plan.js", "test_page_run.js", "test_page_tau.js",
    "test_native_entry.mjs",
)
# The Test workbench's view in the development projection page (web.native_view).
NATIVE_VIEW = {
    "module": "/static/test_native_entry.mjs",
    "asset_paths": {f"/static/{name}": PAGE_ROOT / name for name in PAGE_ASSETS},
    "id": "test", "label": "Test", "icon": "shield-check", "title": "测试目录、运行、TAU 与审查",
    "template": PAGE_ROOT / "test_native_view.html",
}


class TestLabHttp:
    def __init__(self, *, respond, exception_response, serve_bytes, unavailable_response, read_json):
        self.respond = respond
        self.exception_response = exception_response
        self.serve_bytes = serve_bytes
        self.unavailable_response = unavailable_response
        self.read_json = read_json

    def catalog_case(self, request, parsed, route_actor):
        qs = parse_qs(parsed.query)
        case_id = str((qs.get('case_id') or [''])[0]).strip()
        if not case_id:
            return self.respond(request, 400, {'error': 'case_id is required'})
        try:
            return self.respond(request, 200, {'case': test_framework_api.case_definition(case_id)})
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except Exception as exc:
            return self.exception_response(request, exc)

    def _catalog_filters(self, parsed):
        qs = parse_qs(parsed.query)
        filters = {'search': str((qs.get('search') or [''])[0]).strip(), 'importance': qs.get('importance') or [], 'modules': qs.get('module') or [], 'features': qs.get('feature') or [], 'aspects': qs.get('aspect') or [], 'lifecycle': qs.get('lifecycle') or [], 'runners': qs.get('runner') or [], 'design_point_ref': str((qs.get('design_point_ref') or [''])[0]).strip()}
        if str((qs.get('current') or [''])[0]).strip().lower() == 'true':
            filters['current'] = True
        design_value = str((qs.get('is_design_point') or [''])[0]).strip().lower()
        if design_value in {'true', 'false'}:
            filters['is_design_point'] = design_value == 'true'
        live_value = str((qs.get('has_live') or [''])[0]).strip().lower()
        if live_value in {'true', 'false'}:
            filters['has_live'] = live_value == 'true'
        binding_value = str((qs.get('has_design_point_ref') or [''])[0]).strip().lower()
        if binding_value in {'true', 'false'}:
            filters['has_design_point_ref'] = binding_value == 'true'
        return filters

    def catalog_query(self, request, parsed, route_actor):
        try:
            return self.respond(request, 200, test_framework_api.query_case_ids(self._catalog_filters(parsed)))
        except Exception as exc:
            return self.exception_response(request, exc)

    def catalog(self, request, parsed, route_actor):
        try:
            qs = parse_qs(parsed.query)
            filters = self._catalog_filters(parsed)
            projection = str((qs.get('projection') or [''])[0]).strip().lower()
            if projection == 'overview':
                result = test_framework_api.query_overview(actor=route_actor)
            elif projection == 'page':
                try:
                    offset, limit = (int(str((qs.get(name) or [default])[0]).strip() or default) for name, default in (('offset', '0'), ('limit', '100')))
                except ValueError:
                    return self.respond(request, 400, {'error': 'offset 与 limit 必须是整数'})
                result = test_framework_api.query_page(filters, offset=offset, limit=limit)
            elif projection == 'workspace':
                result = test_framework_api.query_workspace(filters, actor=route_actor)
            else:
                result = test_framework_api.query(filters, actor=route_actor)
            result['access'] = request._test_api_access
            return self.respond(request, 200, result)
        except Exception as exc:
            return self.exception_response(request, exc)

    def source(self, request, parsed, route_actor):
        qs = parse_qs(parsed.query)
        case_id = str((qs.get('case_id') or [''])[0]).strip()
        implementation_id = str((qs.get('implementation_id') or [''])[0]).strip()
        try:
            return self.respond(request, 200, test_framework_api.implementation_source(case_id, implementation_id, actor=route_actor))
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except PermissionError as exc:
            return self.respond(request, 403, {'error': str(exc)})
        except (FileNotFoundError, UnicodeError, ValueError) as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except Exception as exc:
            return self.exception_response(request, exc)

    def demo(self, request, parsed, route_actor):
        qs = parse_qs(parsed.query)
        case_id = str((qs.get('case_id') or [''])[0]).strip()
        try:
            return self.respond(request, 200, test_live_adapter.demo_descriptor(case_id))
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except ValueError as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except Exception as exc:
            return self.exception_response(request, exc)

    def demo_frame(self, request, parsed, route_actor):
        qs = parse_qs(parsed.query)
        case_id = str((qs.get('case_id') or [''])[0]).strip()
        session = str((qs.get('session') or [''])[0]).strip()
        try:
            return self.serve_bytes(request, 200, test_live_adapter.demo_frame_html(case_id, session), 'text/html; charset=utf-8', extra_headers={'Content-Security-Policy': "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; form-action 'none'; frame-src 'none'; worker-src 'none'; object-src 'none'", 'Referrer-Policy': 'no-referrer'})
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except ValueError as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except Exception as exc:
            return self.exception_response(request, exc)

    def tau_residents(self, request, parsed, route_actor):
        try:
            return self.respond(request, 200, test_framework_api.tau_resident_status(parse_qs(parsed.query).get('module') or []))
        except ValueError as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except Exception as exc:
            logging.getLogger(__name__).warning('TAU Resident status unavailable: %s; frames=%s',
                                                type(exc).__name__, failure_frames(exc))
            return self.unavailable_response(request)

    def tau_admission(self, request, parsed, route_actor):
        try:
            return self.respond(request, 200, test_framework_api.tau_admission(actor=route_actor))
        except Exception as exc:
            return self.exception_response(request, exc)

    def tau_admission_update(self, request, parsed, route_actor):
        return self._post(request, route_actor, lambda payload, actor: test_framework_api.set_tau_admission(
            payload.get("paused"), payload.get("expected_revision"), actor=actor))

    def run(self, request, parsed, route_actor):
        qs = parse_qs(parsed.query)
        actor = route_actor
        run_id = str((qs.get('run_id') or [''])[0]).strip()
        try:
            return self.respond(request, 200, test_framework_api.get_run(run_id, actor=actor))
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except ValueError as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except PermissionError as exc:
            return self.respond(request, 403, {'error': str(exc)})
        except Exception as exc:
            return self.exception_response(request, exc)

    def _post(self, request, actor, action):
        try:
            payload = self.read_json(request)
            return self.respond(request, 200, action(payload, actor))
        except KeyError as exc:
            return self.respond(request, 404, {'error': str(exc)})
        except PermissionError as exc:
            return self.respond(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return self.respond(request, 400, {'error': str(exc)})
        except OperationError as exc:
            return self.exception_response(request, exc)
        except Exception as exc:
            return self.exception_response(request, exc)

    def preview(self, request, parsed, actor):
        return self._post(request, actor, lambda payload, user: test_framework_api.preview(payload, actor=user))

    def run_start(self, request, parsed, actor):
        def start(payload, user):
            run_request = payload
            case_id = str(payload.get('case_id') or '').strip()
            if case_id and not isinstance(payload.get('select'), dict):
                run_request = {'select': {'case_ids': [case_id]}, 'implementation': {}}
            return test_framework_api.start(run_request, actor=user)
        return self._post(request, actor, start)

    def run_cancel(self, request, parsed, actor):
        return self._post(request, actor, lambda payload, user: test_framework_api.cancel_run(str(payload.get('run_id') or '').strip(), actor=user))

    def retry_tau_team_cleanup(self, request, parsed, actor):
        def retry(payload, user):
            case = payload.get('case_id')
            if 'case_id' in payload and (not isinstance(case, str) or not case.strip()):
                raise ValueError('请指定原用例 ID')
            return test_framework_api.retry_tau_team_cleanup(
                str(payload.get('run_id') or '').strip(), str(payload.get('group_id') or '').strip(),
                actor=user, case_id=case.strip() if case else None)
        return self._post(request, actor, retry)

    def settle_tau_delivery(self, request, parsed, actor):
        def settle(payload, user):
            fields = ("run_id", "group_id", "case_id", "request_id")
            if any(not isinstance(payload.get(key), str) or not payload[key].strip() for key in fields):
                raise ValueError("需要原 run_id、group_id、case_id 和 request_id")
            return test_framework_api.settle_tau_delivery(
                *(payload[key].strip() for key in fields), actor=user,
            )
        return self._post(request, actor, settle)

    def runs_delete(self, request, parsed, actor):
        def delete(payload, user):
            run_ids = payload.get('run_ids')
            if not isinstance(run_ids, list):
                raise ValueError('run_ids 必须是测试运行 ID 数组')
            return test_framework_api.delete_runs(run_ids, actor=user)
        return self._post(request, actor, delete)

    def tau_rotate(self, request, parsed, actor):
        return self._post(request, actor, lambda payload, user: test_framework_api.rotate_tau_resident(str(payload.get('module_id') or '').strip(), actor=user, backend_route_id=str(payload.get('backend_route_id') or '').strip()))

    def tau_configure(self, request, parsed, actor):
        return self._post(request, actor, lambda payload, user: test_framework_api.configure_tau_residents(payload.get('module_ids'), actor=user, backend_route_id=str(payload.get('backend_route_id') or ''), fast=payload.get('fast')))


def routes(portal):
    """The Test Workbench scripts and API (``web.routes``); ``portal`` is the Web shell.

    ``/test/api/`` callers pass the shell's agent-token or session check first.
    """
    http = TestLabHttp(
        respond=lambda *args, **kwargs: http_responses._serve_json(*args, **kwargs),
        exception_response=lambda request, exc: http_responses._serve_exception_json(request, exc),
        serve_bytes=lambda *args, **kwargs: http_documents._serve_bytes(*args, **kwargs),
        unavailable_response=lambda request: http_responses._serve_unavailable_json(request),
        read_json=lambda request: http_request_body._read_bounded_json_object(request),
    )

    def asset(request, parsed, actor):
        name = Path(parsed.path).name
        content_type = "text/css; charset=utf-8" if name.endswith(".css") else "text/javascript; charset=utf-8"
        return http_static_files._serve_static_file(request, PAGE_ROOT / name, content_type)

    api = (
        ('GET', 'catalog', http.catalog), ('GET', 'catalog/case', http.catalog_case),
        ('GET', 'catalog/query', http.catalog_query), ('GET', 'source', http.source),
        ('GET', 'demo', http.demo), ('GET', 'demo-frame', http.demo_frame),
        ('GET', 'tau/residents', http.tau_residents), ('GET', 'run', http.run),
        ('GET', 'tau/admission', http.tau_admission),
        ('POST', 'preview', http.preview), ('POST', 'run', http.run_start),
        ('POST', 'run/cancel', http.run_cancel), ('POST', 'runs/delete', http.runs_delete),
        ('POST', 'tau/cleanup/retry', http.retry_tau_team_cleanup),
        ('POST', 'tau/delivery/settle', http.settle_tau_delivery),
        ('POST', 'tau/resident/rotate', http.tau_rotate), ('POST', 'tau/resident/configure', http.tau_configure),
        ('POST', 'tau/admission', http.tau_admission_update),
    )
    return (
        *(RouteDefinition('GET', f'/static/{name}', asset, 'portal-public-get', phase='public')
          for name in (PAGE_ASSETS if included('test_view') else ())),
        *(RouteDefinition(method, f'/test/api/{path}', handler, f'test-actor-{method.lower()}')
          for method, path, handler in api),
    )
