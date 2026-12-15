"""Bridge requirements are derived from instance bindings, not source accounts."""
from .router_store import RouterStore
from . import configuration as config
from .weixin_store import WeixinStore
from .runtime import WEIXIN_COMPONENTS, COMPONENTS
from management_common import instance_services


def update(instance, phase, plan):
    # RouterStore owns additive schema evolution and rejects unsupported old
    # schemas; the updater cannot turn that rejection into an empty migration.
    router = RouterStore()
    router.init_schema()
    wanted = set(WEIXIN_COMPONENTS) if WeixinStore(router).active_actors() else set()
    from .contacts_store import database, contacts
    with database().read() as connection:
        if contacts(connection):
            wanted.update(COMPONENTS[:2])
    state = config.snapshot(instance)
    group = config.groups(instance, state)
    if group.get('group_ids'):
        wanted.update(COMPONENTS[:2])
    for channel, component in zip(('telegram', 'weixin'), COMPONENTS[1:]):
        if state.get(channel) is False:
            wanted.discard(component)
        elif state.get(channel):
            wanted.add(component)
    wanted = (wanted | {COMPONENTS[0]}) if wanted.intersection(COMPONENTS[1:]) else set()
    registered = set(instance_services.components(instance))
    control = instance_services.controller(instance)
    missing = sorted(wanted - registered)
    blocked = []
    rooms = list((group.get('chatrooms') or {}).values())
    if len(set(rooms)) != len(rooms):
        blocked.append({'component': COMPONENTS[1], 'error': 'duplicate_telegram_room_binding'})
    if group.get('bot_id') and group['bot_id'] != state.get('identity', {}).get('bot_id', group['bot_id']):
        blocked.append({'component': COMPONENTS[1], 'error': 'telegram_bot_identity_conflict'})
    prerequisites = ('nats', 'resource', 'execution', 'society')
    active = {c for c in prerequisites if c in registered and
              control.status(instance_services.unit_name(instance, c))['active'] == 'active'}
    start_services = missing if active else []
    if missing:
        # A partial registered bridge that the administrator stopped is an
        # explicit state. Do not infer consent to enable it from a saved token.
        for component in wanted & registered:
            state = control.status(instance_services.unit_name(instance, component))
            if active and state['active'] != 'active':
                blocked.append({'component': component, 'error': 'required_bridge_explicitly_stopped'})
        for component in prerequisites:
            if component not in registered or (active and component not in active):
                blocked.append({'component': component, 'error': 'bridge_prerequisite_not_running'})
    if phase == 'verify':
        for component in plan.get('start_services', []):
            if component not in registered or control.status(instance_services.unit_name(instance, component))['active'] != 'active':
                blocked.append({'component': component, 'error': 'bridge_not_running'})
    return {'services': missing, 'start_services': start_services, 'required': sorted(wanted), 'blockers': blocked,
            'external_message_roundtrip': 'not_run', 'schema': 'owner_prepared'}
