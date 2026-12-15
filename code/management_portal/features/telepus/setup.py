"""Site-only operations. No ISA request, audit value or response carries a bot token."""
import re
from copy import deepcopy

from management_common import instance_services
from management_common.clock import utc_now_iso
from . import configuration as config
from .configuration import SetupError
from .runtime import TelepusRuntime, COMPONENTS
from .telegram_client import TelegramClient


def verify(value):
    if not value:
        raise SetupError('请先保存 Telegram Bot Token')
    number = config.bot_number(value)
    client = TelegramClient(value, timeout_seconds=8, upload_interface='')
    try:
        bot = client.get_me()['result']
        if (bot.get('is_bot') is not True or bot.get('id') != number
                or not re.fullmatch(r'[a-zA-Z0-9_]{5,32}', bot.get('username', ''))):
            raise SetupError('Bot 身份与凭据不符，请检查 Token')
        if client.get_webhook_info()['result']['url']:
            raise SetupError('已有 Webhook，请先在原服务处理。本站未删除 Webhook')
    except SetupError:
        raise
    except Exception as exc:
        if any(code in str(exc) for code in ('HTTP 401', 'HTTP 404')):
            raise SetupError('Token 无效，请从 BotFather 重新复制') from None
        raise SetupError('无法验证 Bot，请检查 Telegram 网络连接后重试') from None
    return dict(bot_id=number, username=bot['username'], checked=utc_now_iso(),
                reads_all=bot.get('can_read_all_group_messages') is True,
                can_join=bot.get('can_join_groups', True))


def group_views(group):
    rooms = group.get('chatrooms') or {}
    items = []
    for chat in group.get('group_ids') or []:
        key = str(chat)
        local = group.get('policies', {}).get(key, group)
        room = rooms.get(key, '')
        issue = ''
        if room and list(rooms.values()).count(room) != 1:
            issue = '房间重复绑定，请解除冲突'
        elif not local.get('bridge'):
            issue = '缺少桥接成员'
        elif local.get('resident') and not local.get('settings_revision'):
            issue = '缺少值守生效版本'
        items.append(dict(chat=chat, room=room, issue=issue,
                          **{k: local[k] for k in ('resident', 'bridge', 'name', 'guide', 'title') if k in local}))
    return items


def status(instance, runtime, state):
    from .router_store import RouterStore
    group = config.groups(instance, state)
    identity = state.get('identity', {})
    poll = ''
    if identity:
        try:
            poll = RouterStore().get_meta(state.get('prefix', '') + 'telegram_poll')
        except Exception:
            poll = 'unknown'
    return dict(platform=instance_services.platform_name(), services=runtime.status(),
                credential=bool(config.token(instance, state)), identity=identity, poll=poll,
                channels={k: state.get(k) for k in ('telegram', 'weixin')},
                source_label=group.get('source_label', 'Portal'),
                groups=group_views(group))


def manage(instance, body, actor):
    runtime = TelepusRuntime(root=instance.root)
    action = body.get('action')
    if action == 'status':
        return status(instance, runtime, config.snapshot(instance))
    with config.edit(instance) as state:
        if action in ('save', 'verify') or action == 'enable' and body.get('channel') == 'telegram':
            old = config.token(instance, state)
            value = str(body.get('token') or '').strip() if action == 'save' else old
            identity = verify(value)
            before = deepcopy(state)
            group = deepcopy(config.groups(instance, state))
            previous = state.get('identity', {}).get('bot_id') or group.get('bot_id')
            if old and not previous:
                previous = config.bot_number(old)
            changed = previous and previous != identity['bot_id']
            if changed and body.get('replace') != identity['bot_id']:
                return {'confirm': identity}
            router = runtime.status(COMPONENTS[1:2])
            if value != old and (not router['available'] or router['enabled']):
                raise SetupError('更换凭据前请先停用 Telegram，微信可继续运行')
            if changed:
                previous_rooms = list(group.get('chatrooms', {}).values())
                state['prefix'] = f"tg:{identity['bot_id']}:"
                group = {'source_label': group.get('source_label', 'Portal')}
            if action == 'save' or body.get('source_label'):
                source = str(body.get('source_label', '')).strip()
                if source:
                    from .group_support import clean
                    if not clean(source, 48) or '\n' in source or value in source:
                        raise SetupError('请使用不含链接或敏感内容的简短署名')
                    group['source_label'] = source
            group.update(bot_id=identity['bot_id'], username=identity['username'])
            state.update(token=value, identity=identity, groups=group)
            if value != old:
                state['telegram'] = False
            if changed and previous_rooms:
                from .group_setup import apply
                apply(instance, state, group, previous_rooms, previous=before)
            else:
                config.save(instance, state)
        if action in ('enable', 'disable'):
            channel = body.get('channel')
            if channel not in ('telegram', 'weixin'):
                raise SetupError('未知渠道')
            runtime.channel(channel, action == 'enable', state)
        elif action == 'diagnose':
            from .group_setup import check_group, duty_snapshot
            group = config.groups(instance, state)
            chat = body.get('chat')
            if type(chat) is not int or chat not in group.get('group_ids', []):
                raise SetupError('群未绑定')
            check_group(instance, state, chat)
            local = group.get('policies', {}).get(str(chat), group)
            room = group.get('chatrooms', {}).get(str(chat))
            if room:
                from management_portal import permission_system
                if not permission_system.allows_elements(local['bridge'], [('ListChatroomMessages', room),
                                                                              ('CreateChatroomMessage', room)]):
                    raise SetupError('桥接成员的房间权限已失效，请重新授权')
            if local.get('resident') and duty_snapshot(local['resident'], local['bridge']) != local.get('settings_revision'):
                raise SetupError('值守版本已变更，答疑已暂停。请重新保存群配置，同步独立运行')
            return {'ok': True}
        elif action == 'accounts':
            from management_portal.hatg import isa_client
            rows = isa_client.call(actor, 'ListProviderAccounts', {})['accounts']
            return {'accounts': [[r['account_id'], r.get('label') or r['account_id']]
                                 for r in rows if r.get('provider') == 'provider_api']}
        elif action in ('bind', 'unbind', 'check_group', 'options'):
            from .group_setup import configure
            result = configure(instance, state, body, actor)
            if result is not None:
                return result
        elif action not in ('save', 'verify'):
            raise SetupError('未知操作')
        return status(instance, runtime, state)
