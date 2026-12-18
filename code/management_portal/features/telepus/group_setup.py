"""Bind a verified group to a dedicated room, optionally pinning a local responder."""
from copy import deepcopy
import re
import secrets

from management_portal import permission_system
from management_portal.hatg import isa_client
from . import configuration as config
from .configuration import SetupError
from .group_support import clean, digest, safe_snapshot
from .telegram_client import TelegramClient, verify


def bridge_members(rooms):
    """Project the requested rooms from one current, authorized binding snapshot."""
    data = config.snapshot().get('groups', {})
    bindings = data.get('chatrooms', {})
    members = {}
    for key, policy in data.get('policies', {}).items():
        room = bindings.get(key)
        if room in rooms and policy.get('authorized'):
            members.setdefault(room, []).append(policy['bridge'])
    return members


def options(actor):
    def choices(kind):
        rows = []
        cursor = ''
        while True:
            page = isa_client.call(actor, 'SearchResources', dict(resource_type=kind, limit=500, **({'cursor': cursor} if cursor else {})))
            for item in page['items']:
                rid = item['resource_id']
                rows.append([rid, item.get('title') or item.get('name') or rid])
            cursor = page.get('next_cursor')
            if not cursor:
                return rows
    rooms = isa_client.call(actor, 'ListChatrooms', dict(user_id=actor))['chatrooms']
    return dict(rooms=[[r['chatroom_id'], r.get('title') or r['chatroom_id']] for r in rooms],
                residents=choices('resident'), lineages=choices('lineage'), projects=choices('project'))


def check_group(instance, state, chat):
    value = config.token(instance, state)
    identity = verify(value)
    if identity['bot_id'] != state.get('identity', {}).get('bot_id'):
        raise SetupError('请先验证并保存本站 Bot')
    client = TelegramClient(value, timeout_seconds=8, upload_interface='')
    try:
        group = client.call('getChat', dict(chat_id=chat))['result']
        member = client.call('getChatMember', dict(chat_id=chat, user_id=identity['bot_id']))['result']
    except Exception:
        raise SetupError('群不可达，请检查群 ID、Bot 成员身份和网络') from None
    admin = member.get('status') in ('administrator', 'creator')
    allowed = (admin or (member.get('status') == 'member' and group.get('permissions', {}).get('can_send_messages'))
               or (member.get('status') == 'restricted' and member.get('is_member') and member.get('can_send_messages')))
    if group.get('id') != chat or group.get('type') not in ('group', 'supergroup') or not allowed:
        raise SetupError('目标必须为群，且 Bot 具备发言权限')
    return dict(chat=chat, title=group.get('title', ''), reads_all=admin or identity['reads_all'])


def duty_snapshot(resident, actor):
    try:
        snap = isa_client.call(actor, 'GetResidentTextInputSnapshot', dict(resident_id=resident, text='公开答疑配置检查'))
        revision = snap['settings_revision']
        if revision and safe_snapshot(snap, revision):
            return revision
    except Exception:
        pass
    raise SetupError('值守不可用。请使用直连模型、pure 预设，关闭历史、权限申请和子代理，确认账号可用后重新保存。')


def apply(instance, state, group, rooms, *, check=None, previous=None):
    from management_portal.features.chatroom.backend import refresh_bridge_permissions
    old = previous if previous is not None else deepcopy(state)
    state['groups'] = group
    config.save(instance, state)
    try:
        for room in rooms:
            refresh_bridge_permissions(room)
        if check:
            check()
    except Exception:
        config.save(instance, old)
        for room in rooms:
            refresh_bridge_permissions(room)
        raise


def configure(instance, state, body, actor):
    action = body['action']
    if action == 'options':
        return options(actor)
    key = str(body.get('chat', '')).strip()
    if not re.fullmatch(r'-[1-9][0-9]{0,18}', key):
        raise SetupError('请输入负数群 ID，不能使用邀请链接')
    chat = int(key)
    group = deepcopy(config.groups(instance, state))
    ids = group.setdefault('group_ids', [])
    rooms = group.setdefault('chatrooms', {})
    policies = group.setdefault('policies', {})
    old = policies.get(key) or {}
    if action == 'unbind':
        room = rooms.pop(key, '')
        policies.pop(key, None)
        group['group_ids'] = [i for i in ids if i != chat]
        apply(instance, state, group, [room] if room else [])
        return
    verified = check_group(instance, state, chat)
    if action == 'check_group':
        return verified
    if body.get('public') is not True or body.get('title') != verified['title']:
        raise SetupError('请重新核实群名并确认公开与留存范围')
    room = body.get('room') or rooms.get(key)
    if room and (rooms.get(key, room) != room or any(r == room and k != key for k, r in rooms.items())):
        raise SetupError('群或房间已有其他绑定，请先解除')
    lineage = body.get('lineage')
    scope = digest(actor, group['bot_id'], key, lineage, body.get('project'), body.get('request'))
    def create(method, fields, purpose):
        return isa_client.call(actor, method, fields, key='telepus:' + digest(scope, purpose))
    if not room:
        room = create('CreateChatroom', dict(title=('Telegram · ' + verified['title'])[:80]), 'room')['chatroom']['chatroom_id']
    if not permission_system.allows_roles(actor, [('@admin', room)]):
        raise SetupError('需要专用聊天室的管理权限')
    isa_client.call(actor, 'GetChatroom', dict(chatroom_id=room))
    bridge = body.get('bridge') or old.get('bridge') or (group.get('bridge') if chat in ids else '')
    if not lineage and (not bridge or body.get('resident') == 'new'):
        if not body.get('project'):
            raise SetupError('请先选择项目或已有 Lineage')
        lineage = create('CreateLineage', dict(title='Telepus · ' + key, project_id=body['project']), 'lineage')['lineage_id']
    if not bridge:
        bridge = create('CreateResident', dict(lineage_id=lineage, title='Telegram · ' + key,
                        settings=dict(allow_subagents=False, allow_request_permission=False)), 'bridge')['resident_id']
    if not permission_system.allows_roles(actor, [('@admin', bridge)]):
        raise SetupError('需要桥接成员的管理权限')
    isa_client.call(actor, 'GetResident', dict(resident_id=bridge))
    duty = body.get('resident', '')
    guide = str(body.get('guide', '')).strip()
    if guide and not clean(guide, 2000):
        raise SetupError('公开资料限 2000 字，请删除敏感内容、链接及提及')
    if duty == 'new':
        duty = create('CreateResident', dict(lineage_id=lineage, title='群聊值守 · ' + key,
                      provider='provider_api', account_id=body.get('account'),
                      settings=dict(prompt_injection=dict(preset='pure'), allow_subagents=False,
                                    allow_request_permission=False, prompt_context=dict(history=dict(enabled=False)))),
                      'duty')['resident_id']
    policy = dict(bridge=bridge, authorized=True, guide=guide, title=verified['title'])
    if duty:
        if any(k != key and p.get('resident') == duty for k, p in policies.items()):
            raise SetupError('请为不同群选择独立的值守成员')
        if duty == bridge or not permission_system.allows_roles(actor, [('@contributor', duty)]):
            raise SetupError('请选择有权配置的独立值守成员')
        record = isa_client.call(actor, 'GetResident', dict(resident_id=duty))['resident']
        name = str(body.get('name') or record.get('title') or '群聊值守').strip()
        if not clean(name, 60):
            raise SetupError('请检查值守公开名称')
        policy.update(resident=duty, settings_revision=duty_snapshot(duty, bridge), name=name)
    if old.get('bridge') == bridge:
        policy['speaker_resident'] = old.get('speaker_resident', old.get('resident', ''))
    elif chat in ids and bridge == group.get('bridge'):
        policy['speaker_resident'] = group.get('resident', '')
    policy.setdefault('speaker_resident', duty)
    if old.get('binding_key') and all(old.get(k) == v for k, v in policy.items()) and old.get('resident') == policy.get('resident'):
        policy['binding_key'] = old['binding_key']
    else:
        policy['binding_key'] = secrets.token_hex(12)
    policies[key] = policy
    rooms[key] = room
    if chat not in ids:
        ids.append(chat)

    def check():
        if not permission_system.allows_elements(bridge, [('CreateChatroomMessage', room), ('ListChatroomMessages', room)]):
            raise SetupError('当前权限方案未授予桥接成员在专用房间的读写权限')
    apply(instance, state, group, [room], check=check)
