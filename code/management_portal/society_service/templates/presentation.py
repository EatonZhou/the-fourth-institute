"""Disposable template views, derived from the same ownership as installation.

No IDs here identify live Residents. The body remains the full primitive graph;
the hierarchy only declares which owned nodes a Resident menu can unfold.
"""
import re

from . import structure_layout
from .family_duty_sources import DUTY_NAMES


def trigger_label(key):
    return {'route':'事件','queue':'条件','summary':'定时／交接自摘要登记提醒',
            'review':'定时','organization':'事件','info_forward':'收到告知',
            'recruit':'交接自路由','route_review':'交接自路由',
            'recovery':'事件／定时'}.get(key, '事件')


def references(value, path='config'):
    """Executable references, never prose mentioning an identity."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == 'script' and isinstance(item, str):
                # Family Effects can consume bound runtime arguments directly.
                # Read formal argument expressions, not IDs in prompt prose.
                executable='\n'.join(line for line in item.splitlines() if not line.lstrip().startswith('#'))
                for name in re.findall(r'\$\{arguments\.(facade|router|steward|members|family_id|member_done)\}', executable):
                    identity={'members':'member_resident','family_id':'family','member_done':'member_done'}.get(name,name+'_resident')
                    yield identity, path + '.script.arguments.' + name
                # A relay selects from the current Family roster even when the
                # script receives just the chosen ID, not a members argument.
                if 'RelayRequest' in executable:
                    from ..lineage.effect_script import parse, ScriptSyntaxError
                    try:
                        calls = parse(item).calls
                    except ScriptSyntaxError:
                        calls = ()  # Incomplete editor drafts have no executable call.
                    if any(call.instruction == 'RelayRequest' and any(a.name == 'member_id' for a in call.arguments)
                           for call in calls):
                        yield 'member_resident', path + '.script.RelayRequest.member_id'
            if key not in {'prompt', 'guide', 'family_tasks', 'script', 'description', 'title'}:
                yield from references(item, path + '.' + key)
    elif isinstance(value, list):
        for item in value:
            yield from references(item, path)
    elif isinstance(value, str):
        for key in re.findall(r'\{\{([a-zA-Z0-9_:.-]+)\}\}', value):
            yield key, path


def task_entries(body, block):
    """The (wire, trigger, task) triples of the Family tasks a Family block's own wires carry."""
    owned = {e['id'] for e in block['elements']}
    for wire in body['program']['wires']:
        if wire['id'] not in owned:
            continue
        for profile in wire.get('config', {}).get('invoke_profiles', {}).values():
            for trigger, task in profile.get('arguments', {}).get('family_tasks', {}).get('value', {}).items():
                yield wire, trigger, task


def annotate(projection, body, parent, roles, scopes, keys, *, source=None, role_key='', duty=False):
    from .persistence import get_persisted

    snapshots = (source or {}).get('body', {}).get('duty_snapshots', {})
    template_titles = {}

    def name_duty(item):
        identity = item.get('template_id')
        if identity and identity not in template_titles:
            try:
                template_titles[identity] = (snapshots.get(identity) or get_persisted(identity))['title']
            except KeyError:
                template_titles[identity] = ''
        item['short_title'] = template_titles.get(identity) or DUTY_NAMES.get(item['key'], item['title'])

    graph = projection['body']
    visible = {r['key'] for section in ('roles', 'components') for r in graph[section]}
    residents, bindings, owners = {}, {}, {}
    titles = {'facade': '门面', 'router': 'Router', 'steward': 'Steward'}
    own_keys = {keys[e['id']] for scope in scopes for e in scope['elements'] if e['id'] in keys}
    if role_key == 'router':
        own_keys.update({'route_relay', 'relay'})
    used = {}
    for section in ('components', 'wires'):
        for row in graph[section]:
            for end in ('source', 'target'):
                if end in row:
                    used.setdefault(row[end], []).append({'component': row['key'], 'path': end})
            if row['key'] in own_keys:
                for key, path in references(row.get('config', {})):
                    used.setdefault(key, []).append({'component': row['key'], 'path': path})
    # Installation context is not itself a visible graph interface. Preserve
    # only externally referenced Residents, including unbound collection slots.
    graph['roles'] = [r for r in graph['roles'] if not role_key or r['key'] == role_key + '_resident' or r['key'] in used]
    visible = {r['key'] for section in ('roles', 'components') for r in graph[section]}
    for key in roles:
        local = key + '_resident'
        if local in used and local not in visible:
            graph['roles'].append({'key': local, 'from': 'binding', 'title': titles.get(key, '成员集合') if key != 'member' else '成员集合'})
            visible.add(local)
    for key, rid in roles.items():
        local = key + '_resident'
        if local not in visible:
            continue
        own = not duty and (key == role_key if role_key else key != 'member')
        if not own:
            binding_key = 'target' if duty and key == 'steward' else 'members' if key == 'member' else 'peer' if role_key and key in {'router', 'steward'} else key
            bindings[local] = {'key': binding_key, 'type': 'resident', 'direction': 'both',
                               'cardinality': 'many' if key == 'member' else 'one', 'required': key != 'member'}
            continue
        role = next((s for s in scopes if s.get('role', {}).get('key') == key), None)
        meta = role.get('role', {}) if role else {}
        resident = {'key': local, 'title': titles.get(key, key), 'role_key': key,
                    'source': meta.get('source', {}), 'duties': [], 'memories': [], 'members': []}
        resident['settings'] = source['body'].get('resident', {}) if role_key and source else source.get('body', {}).get('resident_settings', {}).get(key, {}) if source else {}
        residents[local] = resident
        memory_ids = set(meta.get('memories', {}).values())
        records = {s['id']: s for s in [*scopes, *(b for b in body['function_blocks'] if b['id'] in memory_ids)]}
        for scope in records.values():
            record = scope.get('duty', {})
            if record.get('holder_id') != rid:
                continue
            members = [keys[e['id']] for e in scope['elements'] if e['id'] in keys]
            params = record.get('parameters', {})
            task = params.get('family_task')
            item = {'key': task or scope['id'], 'title': scope['title'], 'members': members,
                    'memory': record.get('memory'), 'prompt': params.get('prompt', ''),
                    'template_id': params.get('source',{}).get('template_id','')}
            if task:
                resident['duties'].append(item)
            elif record.get('memory'):
                memory_key = next((name for name, identity in meta.get('memories', {}).items() if identity == scope['id']), '')
                resident['memories'].append({**record['memory'], 'key': memory_key, 'title': scope['title'], 'source': '角色记忆'})
            for member in members:
                if member != local:
                    owners[member] = local
                    resident['members'].append(member)
        if role_key and source:
            resident['source'] = {name: source.get(name, '') for name in ('template_id', 'version')}
            resident['editable'] = True
            # Even message-only duties have a menu entry, with an honest empty
            # local graph instead of fabricated Events or duplicate relays.
            from .role_recipes import duties as role_duties
            for item in role_duties(source['body']):
                if not any(d['key'] == item['key'] for d in resident['duties']):
                    resident['duties'].append({**item, 'members': [], 'memory': {'level': 'on_demand', 'prompt': item['guide']}})
    # The legacy recipe's task owner is still explicit; do not invent a role
    # source or make it writable as a second independent definition.
    for wire, trigger, task in task_entries(body, parent):
        owner = residents.get(task.get('role', '') + '_resident')
        if owner and not any(d['key'] == trigger for d in owner['duties']):
            owner['duties'].append({'key': trigger, 'title': task['title'], 'members': [keys[wire['id']]],
                'memory': {'level': 'on_demand', 'prompt': task['guide']}, 'prompt': task['prompt'], 'control': keys[wire['id']]})

    def interface(local, key, title, kind, cardinality='one', required=True):
        if local not in visible:
            graph['components'].append({'key': local, 'kind': 'event_source', 'title': title, 'config': {}})
            visible.add(local)
        bindings[local] = {'key': key, 'type': kind, 'direction': 'both', 'cardinality': cardinality, 'required': required}

    runtime_owners = dict(owners)
    if not role_key and not duty:
        # Position preferences for installed components keep their original
        # Family tracks; the authoring view may fold them into another holder.
        from ..family.roles import owner as original_track
        from .family_duty_sources import task_owner
        for key in visible | {wire['key'] for wire in graph['wires']}:
            current, original = task_owner(key), original_track(key)
            if current==original:
                continue
            if original and original[0]+'_resident' in residents:
                runtime_owners[key]=original[0]+'_resident'
            else:
                runtime_owners.pop(key,None)
    organization_keys={'summary_check','check_summary'}
    if role_key=='steward':
        shared=[key for key in organization_keys if key in visible or any(w['key']==key for w in graph['wires'])]
        if shared:
            interface('binding_family','family','所属 Family','family')
            for key in shared:
                owners[key]='binding_family'
                for resident in residents.values():
                    resident['members']=[m for m in resident['members'] if m!=key]
                    for record in resident['duties']:record['members']=[m for m in record['members'] if m!=key]
            used.setdefault('binding_family',[]).append({'component':'steward_resident','path':'DispatchFamilyTask.summary','purpose':'交接自摘要登记提醒'})
    for resident in residents.values():
        for item in resident['duties']:
            name_duty(item)
            item['trigger'] = trigger_label(item['key'])
            if item['key'] in {'recruit','route_review','info_forward'}:
                from management_portal.hatg.catalog import instruction_catalog

                catalog=instruction_catalog()
                guide=(item.get('memory') or {}).get('prompt','')
                item['instructions']=list(dict.fromkeys(name for name in re.findall(r'\b[A-Z][A-Za-z]+\b',guide)
                                                        if name in catalog))
    all_keys = visible | {w['key'] for w in graph['wires']}
    organization = None
    if not role_key and not duty:
        organization_duties = [
            {'key':'summary_registration','title':'成员做完一轮而没有登记工作摘要时，提醒该成员补登记',
             'trigger':'成员完成业务输入','members':[]},

        ]
        from ..family.roles import organization_duties as installed_organization_duties
        installed={record['duty']['parameters']['family_task']:record for record in installed_organization_duties(body,parent)}
        for item in organization_duties:
            record=installed.get(item['key'])
            if record:
                item.update(title=record['title'],template_id=record['template_id'],
                            members=[keys[e['id']] for e in record['elements'] if e['id'] in keys])
            name_duty(item)
            prefixes=('watch_member_done:',)
            item['members'] = [k for k in all_keys if k in item['members'] or k.startswith(prefixes)]
            for key in item['members']:
                owners[key]='facade_resident'
                for resident in residents.values():
                    resident['members'] = [m for m in resident['members'] if m != key]
                    for record in resident['duties']:
                        record['members'] = [m for m in record['members'] if m != key]
        organization={'title':'Family','duties':organization_duties,'members':[], 'roles':list(residents.values())}
    router = residents.get('router_resident')
    interactions = []
    effect_links=[]
    if router:
        route = next((d for d in router['duties'] if d['key'] == 'route'), None)
        for local in ('facade_inbox', 'watch_facade', 'route_relay', 'relay'):
            if local not in all_keys:
                continue
            # The read-only view folds the route into its actual holder.
            owners[local] = 'router_resident'
            if route and local not in route['members']:
                route['members'].append(local)
        effects = [
            ('router', 'router_resident', 'selection', '选人'),
            ('router', 'member_resident', 'direct', '直达转交'),
            ('route_relay', 'member_resident', 'selected', '转交所选成员'),
        ]
        for source_key, target, effect_key, purpose in effects:
            if source_key in visible and target in visible:
                interactions.append({'key': 'action:' + source_key + ':' + effect_key,
                    'source': source_key, 'target': target, 'label': purpose, 'kind': 'target'})
    route_scope=next((scope for scope in scopes
        if scope.get('duty',{}).get('parameters',{}).get('family_task')=='route'),None)
    if route_scope:
        effect_links=route_scope['duty']['parameters']['family_structure']['organization'].get('handoffs',[])
    elif role_key=='steward':
        from .family_duty_sources import HANDOFFS
        effect_links=[{'effect':effect,'holder':'steward','duty':task,'label':label} for effect,task,label in HANDOFFS]
    steward = roles.get('steward')
    bound_effects = {
        keys.get(wire['target'])
        for wire in body['program']['wires']
        if steward and wire['kind']=='route' and any(
            profile.get('arguments',{}).get('steward',{}).get('value')==steward
            for profile in wire.get('config',{}).get('invoke_profiles',{}).values()
        )
    }
    for link in effect_links:
        effect,target,task=link['effect'],link['holder']+'_resident',link['duty']
        if effect not in bound_effects or effect not in visible or target not in visible:
            continue
        edge='action:'+effect+':'+task
        task_name = DUTY_NAMES[task]
        interactions.append({'key':edge,'source':effect,'target':target,'label':task_name,'kind':'target','duty':task})
        for record in residents.get(target,{}).get('duties',[]):
            if record['key']==task:
                record.setdefault('incoming',[]).append(edge)
    forward=next((record for record in residents.get('steward_resident',{}).get('duties',[])
                  if record['key']=='info_forward'),None)
    if forward:
        if 'facade_resident' not in visible:
            graph['roles'].append({'key':'facade_resident','from':'binding','title':'门面'})
            visible.add('facade_resident')
            bindings['facade_resident']={'key':'facade','type':'resident','direction':'out','cardinality':'one','required':True}
        edge='action:facade:info_forward'
        interactions.append({'key':edge,'source':'facade_resident','target':'steward_resident',
                             'label':DUTY_NAMES['info_forward'],'kind':'target','duty':'info_forward'})
        forward['incoming']=[edge]
        used.setdefault('facade_resident', []).append({'component': 'steward_resident', 'path': 'info_forward.incoming'})
    if role_key:
        from ..family import roles as family_roles
        for row in graph['components']:
            local = row['key']
            if local in own_keys:
                continue
            if local in owners:
                continue
            other = family_roles.owner(local)
            remote = 'facade' if local == 'facade_inbox' else other[0] if other and other[0] != role_key else None
            if remote:
                anchor = remote + '_resident'
                if anchor not in visible:
                    graph['roles'].append({'key': anchor, 'from': 'binding', 'title': titles[remote]})
                    visible.add(anchor)
                bindings[anchor] = {'key': 'peer' if remote in {'router', 'steward'} else remote,
                    'type': 'resident', 'cardinality': 'one', 'required': True}
                used.setdefault(anchor, []).append({'component': local, 'path': 'external primitive'})
                owners[local] = anchor

    if role_key:
        if 'family' in used:
            interface('binding_family', 'family', '所属 Family', 'family')
            used['binding_family'] = used['family']
        shared = next((key for key in visible if key.endswith('member_done') and key in used), None)
        if shared:
            interface(shared, 'member_done', '共享完成事件', 'event_source')
    if not duty:
        # Family-owned primitives remain one shared interface at organization
        # level. Their full graph is retained for the explicit expanded view.
        public = [r['key'] for r in graph['components'] if r['key'] not in owners and r['key'] not in bindings]
        if public:
            shared = 'binding_family' if role_key else 'binding_platform'
            interface(shared, 'family' if role_key else 'platform', 'Family 公共接口', 'family')
            used.setdefault(shared, []).extend({'component': key, 'path': 'external primitive'} for key in public)
            owners.update({key: shared for key in public})
            for wire in graph['wires']:
                if wire['key'] not in owners:
                    owners[wire['key']] = shared
    graph['presentation'] = {'level': 'duty' if duty else 'role' if role_key else 'organization',
                             'residents': residents, 'bindings': bindings, 'owners': owners,
                             'interactions': interactions}
    if duty:
        wires_by_key={w['key']:w for w in graph['wires']}
        connected={(w['source'],w['target']) for w in graph['wires']}
        for local in bindings:
            for use in used.get(local, []):
                component=use['component']
                source_key=wires_by_key[component]['target'] if component in wires_by_key else component
                if source_key not in visible or source_key==local or (source_key,local) in connected:
                    continue
                connected.add((source_key,local))
                interactions.append({'key':'reference:'+source_key+':'+local,'source':source_key,'target':local,
                                     'kind':'reference','label':use.get('purpose','配置引用')})
    if organization:
        graph['presentation']['organization']=organization
    if role_key=='router':
        graph['presentation']['main_chain']=['facade_resident','facade_inbox','router','router_resident','route_relay','member_resident']
    for local, binding in bindings.items():
        binding['uses'] = used.get(local, [])
        incoming = any(owners.get(w['target'], w['target']) == local for w in graph['wires'])
        outgoing = any(owners.get(w['source'], w['source']) == local for w in graph['wires'])
        binding['direction'] = 'both' if incoming and outgoing else 'out' if outgoing else 'in' if incoming else 'reference'
    for row in graph['roles']:
        if row['key'] in bindings and row['from'] != 'target':
            row['from'] = 'binding'
    # All views and application use these coordinates. Collapsing a role never
    # moves its visible Resident anchor away from the placement geometry.
    layout = structure_layout.positions(graph)
    if not duty:
        # Family installation consumes this layout. Display ownership must not
        # move its runtime objects: retain the original Family/role grouping.
        layout_owners = owners
        if not role_key:
            layout_owners = dict(runtime_owners)
            for row in graph['components']:
                if row['key'] not in layout_owners and row['key'] not in bindings:
                    layout_owners[row['key']] = 'binding_platform'
        def owner(key):
            return layout_owners.get(key, key)
        top = [r['key'] for section in ('roles', 'components') for r in graph[section] if r['key'] not in layout_owners]
        if not role_key and 'binding_platform' in layout_owners.values() and 'binding_platform' not in top:
            top.append('binding_platform')
        edges = [{**w, 'source': owner(w['source']), 'target': owner(w['target'])} for w in
                 [*graph['wires'], *(interactions if role_key == 'router' else [])]]
        compact = structure_layout.positions({'roles': [{'key': key} for key in top],
            'wires': [w for w in edges if w['source'] != w['target']]})
        # Explicit executable references can be visible without a wire. Their
        # evidence stays a reference; never fabricate an event or connecting edge.
        if len(compact) > 4 and len({p['x'] for p in compact.values()}) == 1:
            compact = {key: {'x': 25 + (i // 3) * 30, 'y': 25 + (i % 3) * 25} for i, key in enumerate(top)}
        layout.update(compact)
        for key in set(layout_owners.values()):
            members = [r['key'] for r in graph['components'] if layout_owners.get(r['key']) == key]
            origin = compact[key]
            for i, member in enumerate(members):
                layout[member] = {'x': origin['x'] + 20 + (i // 4) * 20, 'y': origin['y'] + (i % 4 - 1.5) * 16}
    if role_key == 'router':
        # The role's expanded view reads left-to-right through the actual
        # selection and relay stages; the Steward is a side recipient.
        layout.update({key:{'x':x,'y':y} for key,x,y in (
            ('facade_resident',12,50),('facade_inbox',26,50),('router',40,50),('router_resident',52,50),
            ('route_relay',72,50),('member_resident',92,50),('steward_resident',72,84),
        ) if key in visible})
    graph['layout'] = layout
    return projection
