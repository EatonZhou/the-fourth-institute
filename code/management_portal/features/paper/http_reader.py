"""Independent dual-auth Reader routes; installed only by explicit route assembly."""
from dataclasses import replace
from os import fstat
from urllib.parse import parse_qs
from management_portal.web.http_media_range import plan_media_response
from management_portal.web.http_routes import RouteDefinition
from management_portal.features.paper.reader_annotations import Conflict, MAX_BYTES


def routes(*, service, get_auth, authenticate, read_json, respond):
    def route(request, parsed, _actor):
        try:
            auth = get_auth(request)
            if not auth: return respond(request, 401, {'error': 'authentication required'})
            actor = authenticate(auth)
            if not actor or request.headers.get('X-Reader-Principal') != actor:
                return respond(request, 409, {'error': 'principal changed; reopen Reader'})
            payload = {k: values[0] for k, values in parse_qs(parsed.query).items()}
            with service.pdf(actor, payload) as stream:
                stat = fstat(stream.fileno())
                plan = plan_media_response(request, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
                replace(plan, cache_control='private, no-store').send_headers(request, 'application/pdf')
                if plan.status in (200, 206):
                    stream.seek(plan.start)
                    remaining = plan.length
                    while remaining:
                        chunk = stream.read(min(remaining, 65536))
                        if not chunk: break
                        request.wfile.write(chunk)
                        remaining -= len(chunk)
            return
        except PermissionError: return respond(request, 403, {'error': 'Paper access denied'})
        except (KeyError, FileNotFoundError): return respond(request, 404, {'error': 'Paper or version missing'})
        except Conflict as exc: return respond(request, 409, {'error': str(exc)})
        except ValueError as exc: return respond(request, 400, {'error': str(exc)})
    return (RouteDefinition('GET', '/paper/api/reader/pdf', route, 'paper-reader', phase='dual-auth'),)


def production_routes(portal=None, *, get_auth=None, read_json=None, respond=None):
    from management_portal.web import http_auth, http_request_body, http_responses
    from management_portal.web.page_api_auth import authorize
    from management_portal.features.paper.reader_service import production_service
    return (*routes(service=production_service(), get_auth=get_auth or http_auth._get_agent_api_auth,
        authenticate=authorize, read_json=read_json or http_request_body._read_request_json,
        respond=respond or http_responses._serve_json),
        RouteDefinition('GET', '/paper/reader-assets/', reader_asset, 'paper-reader-assets', match='prefix'))


def reader_asset(request, parsed, actor):
    from pathlib import Path
    import mimetypes
    from urllib.parse import unquote
    from management_portal.web.http_files import _serve_media_file
    from management_portal.web.http_responses import _send_empty
    root = Path(__file__).parent / 'reader_app/zotero_prototype/upstream'
    path = (root / unquote(parsed.path.removeprefix('/paper/reader-assets/'))).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file(): return _send_empty(request, 404)
    return _serve_media_file(request, path, mimetypes.guess_type(path)[0] or 'application/octet-stream')
