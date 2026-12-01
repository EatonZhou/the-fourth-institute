"""Personal Family Mute and Solo policy.

The caller owns preferences; the message author owns the immutable routing
snapshot. Neither changes Family membership, intake or another viewer's chat.
Admission captures the policy in the same transaction as the facade input.
"""
from management_common.actor_identity import canonical_actor_id

from . import chat_storage as family_chat_storage
from ..domain_ports import resident_domain_port


def _solo_notice_key(facade_id, actor):
    import hashlib
    return 'phone_solo_' + hashlib.sha256(f'{facade_id}:{canonical_actor_id(actor)}'.encode()).hexdigest()[:32]


def _db():
    from ..state_store import get_lineage_data_store
    return get_lineage_data_store().database


def read(facade, actor):
    with _db().read() as c:
        return family_chat_storage.read_policy(c, facade['resident_id'], actor)


def get(facade_id, actor):
    from . import facade as family_facade; from ..resident import record_domain as resident_record_domain
    target = resident_record_domain.resolve_resident_runtime_target(facade_id, actor, require_visible=True)
    if not family_facade.is_facade(target.record):
        raise ValueError('目标必须是 Family 门面')
    result = read(target.record, actor)
    if (target.record.get('family') or {}).get('personal_ama_id'):
        from ..lineage import graph_state as lineage_graph_state
        result['solo_notice_token'] = lineage_graph_state.read_cell(
            target.record['lineage_id'], _solo_notice_key(facade_id, actor))['value'] or ''
    return _with_nested_title(target.record, result)


def _with_nested_title(facade, result):
    from .roster import member_view
    solo = result["solo_member_id"]
    if solo and solo_route(facade, solo) != solo:
        result["solo_member_title"] = member_view(solo)["title"] or solo
    return result


def change(facade_id, actor, member_id, control, enabled):
    from .. import changes; from . import facade as family_facade; from ..resident import record_domain as resident_record_domain
    target = resident_record_domain.resolve_resident_runtime_target(facade_id, actor, require_visible=True)
    if not family_facade.is_facade(target.record):
        raise ValueError('目标必须是 Family 门面')
    if control not in {'mute', 'solo'} or type(enabled) is not bool:
        raise ValueError('control 必须为 mute 或 solo，enabled 必须为布尔值')
    direct = member_id in family_facade.family_member_ids(target.record)
    if control == 'solo' and enabled:
        with _db().read() as c:
            if c.execute("SELECT 1 FROM family_residents WHERE resident_id=%s AND role='facade'", (member_id,)).fetchone():
                raise ValueError('Solo 请选择实际对话成员')
            direct = direct or bool(family_chat_storage.solo_hop(c, facade_id, member_id))
    if not direct:
        # Stale personal settings can always be cleared, never enabled for a nonmember.
        policy = read(target.record, actor)
        selected = policy['solo_member_id'] == member_id if control == 'solo' else member_id in policy['muted_member_ids']
        if enabled or not selected:
            raise ValueError('只能选择本 Family 的业务成员')
    def write(c):
        identity = canonical_actor_id(actor)
        c.execute('INSERT INTO family_chat_preferences(facade_id,actor) VALUES (%s,%s) ON CONFLICT DO NOTHING', (facade_id, identity))
        c.execute('SELECT actor FROM family_chat_preferences WHERE facade_id=%s AND actor=%s FOR UPDATE', (facade_id, identity))
        policy = family_chat_storage.read_policy(c, facade_id, identity)
        muted = policy['muted_member_ids']
        solo = policy['solo_member_id']
        if control == 'mute':
            muted = sorted((set(muted) | {member_id}) if enabled else (set(muted) - {member_id}))
        elif enabled:
            solo = member_id
        elif solo == member_id:
            solo = ''
        if solo != policy['solo_member_id'] and (target.record.get('family') or {}).get('personal_ama_id'):
            from ..lineage import graph_state as lineage_graph_state
            import secrets
            # Companion notification generation; the actual preference stays
            # in family_chat_preferences. Reopening the same Solo gets a new token.
            lineage_graph_state.update_cell(target.record['lineage_id'], _solo_notice_key(facade_id, identity),
                                            secrets.token_hex(16))
        c.execute('UPDATE family_chat_preferences SET muted_member_ids=%s,solo_member_id=%s WHERE facade_id=%s AND actor=%s',
                  (muted, solo, facade_id, identity))
        return {'muted_member_ids': muted, 'solo_member_id': solo}
    result = _db().write(write)
    changes.resident_changed(facade_id)
    return _with_nested_title(target.record, result)


def allowed(facade, policy):
    from . import facade as family_facade
    members = family_facade.family_members(facade)
    solo = policy.get('solo_member_id')
    hop = solo_route(facade, solo) if solo else None
    return [m for m in members if m == hop] if solo else [m for m in members if m not in policy.get('muted_member_ids', [])]


def solo_route(facade, solo):
    with _db().read() as c:
        return family_chat_storage.solo_hop(c, facade['resident_id'], solo) or solo


def validate_target(facade, message, member_id):
    from management_common.async_questions import answered_set
    from management_common.resident_handoff_cards import selected_card
    from . import routing_policy
    if resident_domain_port.is_personal_mobile_message(facade, message):
        return  # Web preferences do not constrain mobile delivery; roster/quota still apply.
    policy = routing_policy.routing_snapshot(facade, message)
    quoted = routing_policy.quoted_member(facade, message)
    if (answered_set(message) or selected_card(message)) and quoted == member_id:
        return
    solo = policy['solo_member_id']
    if (solo and member_id != solo_route(facade, solo)) or (not solo and member_id in policy['muted_member_ids'] and quoted != member_id):
        raise ValueError('该成员不在发送者的 Solo/Mute 路由范围内')


def filter_messages(facade, actor, messages):
    policy = read(facade, actor)
    solo = policy['solo_member_id']
    muted = set(policy['muted_member_ids'])
    if not solo and not muted:
        return messages
    from . import facade as family_facade
    members = set(family_facade.family_member_ids(facade))
    def visible(message):
        if resident_domain_port.is_personal_mobile_message(facade, message):
            return True
        relay = message.get('family_reply') or message.get('relay') or message.get('family_context') or message.get('family_history') or {}
        if (relay.get('request_channel') or {}).get('kind') in {'weixin', 'telegram'}:
            return True
        if solo and (relay.get('solo_member_id') or relay.get('resident_id')):
            return (relay.get('solo_member_id') or relay['resident_id']) == solo
        chain = [item.get('resident_id') for item in relay.get('via', [])] + [relay.get('resident_id'), (message.get('origin', {}).get('initiated_by') or {}).get('id')]
        owner = next((rid for rid in chain if rid in members or rid == solo), '')
        if not owner:
            owner = family_facade.outward_quote_owner(facade, message)
        return not owner or (owner == solo if solo else owner not in muted)
    return [m for m in messages if visible(m)]


def project(facade, actor, snapshot):
    policy = read(facade, actor)
    snapshot['family_facade']['chat_preferences'] = policy
    before = snapshot.get('messages', [])
    after = filter_messages(facade, actor, before)
    hidden = {m['message_id'] for m in before} - {m['message_id'] for m in after}
    snapshot['messages'] = after
    for key in ('input_states', 'queue'):
        if isinstance(snapshot.get(key), list):
            snapshot[key] = [item for item in snapshot[key] if item.get('message_id') not in hidden]
    queue = snapshot.get('queue')
    if isinstance(queue, dict):
        queue['items'] = [item for item in queue.get('items', []) if item.get('message_id') not in hidden]
    return snapshot
