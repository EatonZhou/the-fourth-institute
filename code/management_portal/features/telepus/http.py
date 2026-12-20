"""Browser session endpoints. Secret input never enters the instruction system."""
from types import SimpleNamespace

from management_common.instance.manifest import current_instance
from management_portal import permission_system
from management_portal.web import http_auth, http_request_body, http_responses
from . import configuration as config
from .setup import manage


def personal(instance, body, actor):
    from . import watchboard
    context = SimpleNamespace(actor=actor)
    operation = body.get('action')
    if operation != 'status':
        args = {key: body[key] for key in ('id_token', 'previous_id_token', 'session_id', 'pin',
                                           'mention', 'question', 'lineage_failure') if key in body}
        result = watchboard.act(context, operation, args)
        if 'binding' in result and result['binding'].get('status') not in ('active', 'unbound'):
            return result
    view = watchboard.project(context)
    state = config.snapshot(instance)
    return dict(username=state.get('identity', {}).get('username', ''),
                telegram=next((u['telegram_user_id'] for u in view['telegram_users']['users'] if u['current_actor']), ''),
                weixin=next((u for u in view['weixin_users']['users'] if u['current_actor']), {}),
                weixin_disabled=state.get('weixin') is False)


def endpoint(operation):
    def handle(request, parsed, actor):
        respond = http_responses._serve_json
        if (not actor or actor != http_auth._get_session_username(request)
                or request.headers.get('X-Telepus') != '1'
                or request.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'
                or operation is manage and not permission_system.allows(actor, 'SetTelepusEnabled', {})):
            return respond(request, 403, {'error': '需要有效登录和相应的 Telepus 操作权限'})
        try:
            body = http_request_body._read_bounded_json_object(request, max_bytes=16384)
            result = operation(current_instance(), body, actor)
        except config.SetupError as exc:
            return respond(request, 400, {'error': str(exc)})
        except Exception as exc:
            if operation is personal and isinstance(exc, ValueError):
                return respond(request, 400, {'error': str(exc)})
            return respond(request, 503, {'error': '操作未完成，请刷新状态并检查实例服务、绑定权限和网络'})
        return respond(request, 200, result)
    return handle


def routes(_shell=None):
    return tuple(http_auth._principal_route('POST', '/api/telepus/' + name, endpoint(operation), 'telepus')
                 for name, operation in [('site', manage), ('personal', personal)])
