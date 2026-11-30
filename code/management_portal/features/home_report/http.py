"""Authenticated report/media presentation routes for the optional Home widget."""
from __future__ import annotations

from urllib.parse import parse_qs

from management_portal.web import http_auth, http_request_body, http_responses
from management_portal.features.home_report import revision_actions
from management_portal.features.home_report.store import ReportStore, revision_number, authored_package_required
from management_portal.features.home_report.persistent_media import PersistentMedia
from management_portal.features.home_report.media import MediaStore
from management_portal.resources.errors import ResourceVersionConflict
from management_portal.web.http_media_range import plan_media_response

_MEDIA = None
RESOURCE_ROUTES = {'report': ('/home-report', 'id')}


def media_store():
    global _MEDIA
    if _MEDIA is None:
        _MEDIA = MediaStore()
    return _MEDIA


def _get(request, parsed, actor):
    try:
        query = parse_qs(parsed.query)
        target = {key: query.get(key, [""])[0] for key in ("kind", "id", "focus")}
        if target['kind'] == 'report' or target['id'].startswith('report_'):
            report = ReportStore().response(target['id'], actor, query.get('revision', [None])[0])
            return http_responses._serve_json(request, 200, report)
        authored_package_required()
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _explanations(request, parsed, actor):
    try:
        from management_portal.features.home_report.explanations import ExplanationReports
        service = ExplanationReports(ReportStore())
        if request.command == 'POST':
            value = http_request_body._read_bounded_json_object(request, max_bytes=8192)
            result = service.register(value, actor)
        else:
            query = parse_qs(parsed.query)
            value = {key: query.get(key, [''])[0] for key in ('address', 'sha256')}
            result = service.lookup(value, actor)
        return http_responses._serve_json(request, 200, result)
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _generate(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request, max_bytes=4096)
        state = PersistentMedia(ReportStore()).start(body.get('report_id'), body.get('revision'), actor,
            retry=body.get('retry') is True, quality=body.get('quality', 'medium'))
        return http_responses._serve_json(request, 202, state)
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _cancel_media(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request,max_bytes=4096)
        result = PersistentMedia(ReportStore()).cancel(body.get('report_id'),body.get('revision'),actor,quality=body.get('quality','medium'))
        return http_responses._serve_json(request,200,result)
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _validate(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request, max_bytes=256000)
        result = revision_actions.validate_sources(
            actor, report_id=body.get('report_id'), revision=body.get('revision'), sources=body.get('sources'))
        return http_responses._serve_json(request, 200, result)
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _origin(request, parsed, actor):
    try:
        key = parse_qs(parsed.query).get('origin_key',[''])[0]
        return http_responses._serve_json(request,200,ReportStore().origin(actor,key))
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _save(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request,max_bytes=8192)
        # Old save controls may reopen an existing fixed binding. New works
        # use the explanation registration endpoint; no automatic review here.
        result = ReportStore().reopen_origin(body, actor)
        return http_responses._serve_json(request,200,result)
    except ResourceVersionConflict as exc:
        return http_responses._serve_json(request,409,{'error':str(exc)})
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _refresh(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request,max_bytes=131072)
        changes = {key: body[key] for key in ('expected_revision', 'quality', 'content') if key in body}
        result = revision_actions.refresh(body.get('report_id'), actor, changes)
        return http_responses._serve_json(request,200,result)
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _review(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request, max_bytes=4096)
        result = revision_actions.submit_review(
            body.get('report_id'), body.get('revision'), actor, video=body.get('video') is True)
        return http_responses._serve_json(request, 200, result)
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _delete(request, parsed, actor):
    try:
        body = http_request_body._read_bounded_json_object(request,max_bytes=4096)
        # Same domain owner as UnregisterResource, with this form's CAS checked
        # inside the deletion lock rather than a preflight request race.
        result = ReportStore().delete(body.get('report_id'),actor,revision_number(body.get('expected_revision')))
        return http_responses._serve_json(request,200,result)
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _attach(request, parsed, actor):
    try:
        body=http_request_body._read_bounded_json_object(request,max_bytes=8192)
        result = revision_actions.attach(body.get('report_id'), actor, body.get('expected_revision'), body.get('address'))
        return http_responses._serve_json(request,200,result)
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _persistent(request, parsed, actor, params):
    try:
        store = ReportStore()
        identifier, number = params['id'], params['revision']
        if not params.get('file'):
            return http_responses._serve_json(request,200,PersistentMedia(store).status(identifier,number,actor,quality=params.get('quality','medium')))
        if params.get('quality'):
            path, mime = PersistentMedia(store).file(identifier,number,params['file'],actor,quality=params['quality'])
        else:
            path, mime = store.file(identifier,number,params['file'],actor)
        stat = path.stat()
        response = plan_media_response(request,size=stat.st_size,mtime_ns=stat.st_mtime_ns,download=True)
        response.send_headers(request,mime,extra_headers={'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})
        if response.status in {200,206}:
            with path.open('rb') as stream:
                stream.seek(response.start)
                remaining = response.length
                while remaining:
                    chunk = stream.read(min(remaining,256*1024))
                    if not chunk:
                        break
                    request.wfile.write(chunk)
                    remaining -= len(chunk)
    except (BrokenPipeError,ConnectionResetError):
        return
    except Exception as exc:
        return http_responses._serve_exception_json(request,exc)


def _media(request, parsed, actor, params):
    try:
        job, filename = params["job"], params.get("file")
        if not filename:
            return http_responses._serve_json(request, 200, media_store().status(job, actor))
        path, content_type = media_store().file(job, filename, actor)
        stat = path.stat()
        response = plan_media_response(request, size=stat.st_size, mtime_ns=stat.st_mtime_ns, download=True)
        response.send_headers(request, content_type, extra_headers={"X-Content-Type-Options": "nosniff"})
        if response.status not in {200, 206}:
            return
        with path.open("rb") as stream:
            stream.seek(response.start)
            remaining = response.length
            while remaining:
                chunk = stream.read(min(remaining, 256 * 1024))
                if not chunk:
                    break
                request.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        return
    except Exception as exc:
        return http_responses._serve_exception_json(request, exc)


def _page(request, parsed, actor):
    # Standalone QA/deep-link entry uses exactly the same component as Home.
    page = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title data-portal-site-title='["来源汇报"]'>来源汇报</title><link rel="stylesheet" href="/static/portal_components.css">
<link rel="stylesheet" href="/static/home_report.css">
<link rel="stylesheet" href="/static/home_explanation.css">
<link rel="stylesheet" href="/static/portal_components_markdown.css">
<script type="module" src="/static/portal_foundation.mjs"></script>
<script defer src="/static/portal_api.js"></script>
<script defer src="/static/portal_instruction_client.js"></script>
<script defer src="/static/portal_ui_primitives.js"></script>
<script defer src="/static/portal_toolbar.js"></script>
<script defer src="/static/portal_resource_routes.js"></script>
<script defer src="/static/portal_preview_contract.js"></script>
<script defer src="/static/portal_resource_chips.js"></script>
<script defer src="/static/portal_file_links.js"></script>
<script defer src="/static/portal_preview_runtime.js"></script>
<script defer src="/static/portal_pdf_preview.js"></script>
<script defer src="/static/portal_preview_renderers.js"></script>
<script defer src="/static/markdown.js"></script>
</head><body><main data-home-report-standalone></main><script defer src="/static/home_explanation.js"></script>
<script type="module" src="/static/home_report.js"></script></body></html>'''
    from management_portal.web.http_documents import _serve_bytes
    return _serve_bytes(request, 200, page.encode(), "text/html; charset=utf-8")


def _catalog_page(request, parsed, actor):
    from management_portal.web import frontend_assets
    from management_portal.web.http_documents import _serve_bytes
    template = frontend_assets.catalog().template("resource_catalog.html")
    return _serve_bytes(request, 200, template.read_bytes(), "text/html; charset=utf-8")


def routes(_shell=None):
    route = http_auth._principal_route
    return (route("GET", "/resource/report", _catalog_page, "home-report", page=True),
            route("GET", "/resource/report/", _catalog_page, "home-report", page=True),
            route("GET", "/api/home-report", _get, "home-report"),
            route('GET','/api/home-report/explanations',_explanations,'home-report'),
            route('POST','/api/home-report/explanations',_explanations,'home-report'),
            route('GET','/api/home-report/origin',_origin,'home-report'),
            route('POST','/api/home-report/save',_save,'home-report'),
            route('POST','/api/home-report/refresh',_refresh,'home-report'),
            route('POST','/api/home-report/review',_review,'home-report'),
            route('POST','/api/home-report/delete',_delete,'home-report'),
            route('POST','/api/home-report/attachments',_attach,'home-report'),
            route('GET','/api/home-report/reports/{id}/{revision}/media',_persistent,'home-report',match='template'),
            route('GET','/api/home-report/reports/{id}/{revision}/media/{quality}',_persistent,'home-report',match='template'),
            route('GET','/api/home-report/reports/{id}/{revision}/media/{quality}/file/{file}',_persistent,'home-report',match='template'),
            route('GET','/api/home-report/reports/{id}/{revision}/file/{file}',_persistent,'home-report',match='template'),
            route("POST", "/api/home-report/validate", _validate, "home-report"),
            route("POST", "/api/home-report/media", _generate, "home-report"),
            route("POST", "/api/home-report/media/cancel", _cancel_media, "home-report"),
            route("GET", "/api/home-report/media/{job}", _media, "home-report", match="template"),
            route("GET", "/api/home-report/media/{job}/{file}", _media, "home-report", match="template"),
            route("GET", "/home-report", _page, "home-report", page=True))
