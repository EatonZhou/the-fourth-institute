"""Family recipe editing projects the same graph that installation generates.

The projection is disposable: local role keys stand for application-time IDs.
Only recipe fields are saved; platform-owned wiring has a single runtime owner.
"""
from copy import deepcopy

from . import role_recipes
from .family_reconcile import reconcile_in_body, values as family_values
from .presentation import annotate, task_entries
from .registry import TemplateError
from .values import replace_references
from ..family import tasks as family_tasks


def apply_tasks(body, block, tasks):
    if not isinstance(tasks, dict):
        raise TemplateError('Family tasks 必须是场景对象')
    if block['family'].get('role_bindings'):
        from ..family import roles as family_roles
        available = family_roles.configured(body, block)
        if set(tasks) - set(available):
            raise TemplateError('Family 模板包含未安装的工作场景')
        for role in family_roles.role_blocks(body, block):
            for duty in family_roles.duties(body, role):
                trigger = duty['duty']['parameters'].get('family_task')
                fields = tasks.get(trigger, {})
                if not isinstance(fields, dict) or set(fields) - {'guide', 'prompt'}:
                    raise TemplateError('Family 场景只允许修改指南和触发提示词')
                if 'guide' in fields:
                    duty['duty']['memory']['prompt'] = fields['guide']
                if 'prompt' in fields:
                    duty['duty']['parameters']['prompt'] = fields['prompt']
        return
    available = {trigger for _, trigger, _ in task_entries(body, block)}
    if set(tasks) - available:
        raise TemplateError('Family 模板包含不受支持的工作场景')
    for trigger, fields in tasks.items():
        if not isinstance(fields, dict) or set(fields) - {'guide', 'prompt'}:
            raise TemplateError('Family 场景只允许修改指南和触发提示词')
    for _, trigger, task in task_entries(body, block):
        task.update(deepcopy(tasks.get(trigger, {})))
    try:
        family_tasks.validate_routes(body, block)
    except ValueError as exc:
        raise TemplateError(str(exc)) from exc


def generate(recipe, *, resolve_roles=False, source=None):
    roles = {key: 'resident_' + str(index).zfill(12)
             for index, key in enumerate(('facade', 'steward', 'router', 'member'), 1)}
    from .family_duty_sources import family_choices, validate_composition
    sources=role_recipes.resolve(recipe.get('role_templates',{}), recipe.get('role_duty_orders'),
                                 versions=(source or {}).get('dependency_versions')) if resolve_roles else {}
    organization=recipe.get('duties',[]) if resolve_roles else []
    values,duty_arguments=family_choices(recipe if resolve_roles else {**recipe,'duty_parameters':{}},sources,organization)
    block = {'id': 'fbi_000000000001', 'title': 'Family', 'elements': [],
             'family': {**family_values(values), **roles, 'title': 'Family', 'members': [roles['member']]}}
    body = {'lineage_id': 'lineage_000000000001', 'nodes': [{'id': rid} for rid in roles.values()],
            'function_blocks': [block], 'program': {'components': [], 'wires': []}}
    reconcile_in_body(body, block, 'template-preview')
    if sources or organization:
        from ..family import role_composition as family_role_composition
        block['family']['duty_arguments']=duty_arguments
        validate_composition(sources,organization)
        family_role_composition.assemble(body, block, sources, 'template-preview', organization, source)
        from .family_duty_sources import bind_local_members
        from ..lineage.member_staging import MemberStaging
        with MemberStaging("template-preview", preview=True) as staged:
            bind_local_members(body, block, staged)
        reconcile_in_body(body, block, 'template-preview', installing=True)
    apply_tasks(body, block, recipe.get('tasks', {}))
    return body, block, roles


def local_key(key, roles):
    for role, identity in roles.items():
        key = key.replace(identity, role + '_resident')
    return key


def placement(recipe, destination, *, source=None):
    from . import structure_layout
    return structure_layout.placed(project({**(source or {}), 'kind': 'familize', 'body': recipe})['body'], destination)


def place_generated(body, block, layout):
    """Position newly assembled Family content from its real recipe projection.

    Existing members are external anchors and retain their own coordinates.
    This runs only on explicit assembly, never during roster reconciliation.
    """
    family = block['family']
    roles = {role: family[role] for role in ('facade', 'steward', 'router')}
    from ..family.definition import family_elements
    keys = {row['id']: row['key'] for row in family_elements(body, block)}
    for component in body['program']['components']:
        key = local_key(keys.get(component['id'], ''), roles)
        if key in layout:
            component.update(layout[key])


def project(template):
    body, parent, roles = generate(template['body'], resolve_roles=True, source=template)
    from ..family import roles as family_roles
    scopes = [parent, *family_roles.role_blocks(body,parent), *family_roles.organization_duties(body,parent)]
    for role in family_roles.role_blocks(body,parent):
        scopes.extend(family_roles.duties(body,role))
    return project_body(body,parent,roles,scopes,source=template)


def project_body(body, parent, roles, scopes, *, duty=False, role_key='', source=None):
    block = scopes[0]
    keys = {e['id']: e['key'] for b in body['function_blocks'] for e in b['elements']}
    keys = {identity: local_key(key, roles) for identity, key in keys.items()}
    keys.update({rid: role + '_resident' for role, rid in roles.items()})
    keys.update({body['lineage_id']: 'lineage', parent['id']: 'family'})
    owned = {e['id'] for scope in scopes for e in scope['elements']}
    # Routing finishes in Family-owned relay primitives. Include those real
    # objects in the Router view without moving or cloning runtime ownership.
    if role_key == 'router':
        owned.update(identity for identity, key in keys.items() if key in {'relay', 'route_relay'})
    wires = [w for w in body['program']['wires'] if w['id'] in owned]
    # Include referenced external nodes (e.g. the shared completion signal).
    visible = owned | {w[end] for w in wires for end in ('source', 'target')}
    if role_key == 'steward':
        visible.update(identity for identity,key in keys.items() if key in {'router','route_relay'})

    references = {identity: '{{' + key + '}}' for identity, key in keys.items()}

    def row(item):
        return {'key': keys[item['id']], 'kind': item['kind'], 'title': item.get('title', ''),
                'config': replace_references(item.get('config', {}), references),
                **{field: deepcopy(item[field]) for field in ('source_port', 'target_port', 'control_kind', 'control_settings') if field in item},
                **({end: keys[item[end]] for end in ('source', 'target')} if 'source' in item else {})}

    controls = {}
    if duty:
        controls = {'periodic_review': [{'field': 'interval_seconds'}],
                    'notify_periodic_review': [{'field': 'guide'}, {'field': 'prompt'}]}
    else:
        if source and source['kind']=='familize' and source['body'].get('role_templates'):
            controls = {
                local:[{'parameter_duty':task,'field':name,'label':label,'type':kind,'value':value}]
                for local,task,name,label,kind,value in (
                    ('periodic_review','review','review_interval_seconds','回顾间隔（秒）','integer',parent['family']['review_interval_seconds']),
                    ('relay','route','route_threshold','低置信度阈值','integer',parent['family']['route_threshold']),
                    ('route','route','goal','路由目标','text',parent['family']['goal']),
                    ('member_queue','queue','queue_length_threshold','队列积压阈值','integer',
                     parent['family'].get('duty_arguments',{}).get('queue',{}).get('queue_length_threshold',1)),
                )
            }
        else:
            controls = {'periodic_review': [{'field': 'review_interval_seconds'}],
                        'relay': [{'field': 'route_threshold'}], 'route': [{'field': 'goal'}]}
        for wire, trigger, task in task_entries(body, block):
            controls.setdefault(keys[wire['id']], []).extend(
                {'task': trigger, 'field': field, 'label': task['title'] + ' · ' + label, 'value': task[field]}
                for field, label in (('guide', '指南'), ('prompt', '触发提示词')))
    groups = []
    for scope in scopes:
        if scope.get('role'):
            descendants = {e['id'] for child in scopes if child['id'] in scope['role']['duties'].values() for e in child['elements']}
            groups.append({'key': keys.get(scope['id'], scope['id']), 'title': scope['title'],
                'members': sorted(keys[e] for e in owned & (descendants | {r['id'] for r in scope['elements']}) if e in keys),
                'resident': scope['role']['key'] + '_resident'})
    projection = {'body': {
        'roles': [{'key': role + '_resident', 'from': 'target' if role_key or role == ('steward' if duty else 'member') else 'new',
                   'title': {'facade': '门面', 'router': 'Router', 'steward': 'Steward', 'member': '成员（按名册展开）'}[role]}
                  for role, rid in sorted(roles.items(), key=lambda pair: pair[0] != role_key) if (not duty and not role_key) or rid in visible or role == ('steward' if duty else role_key)],
        'components': [row(c) for c in body['program']['components'] if c['id'] in visible],
        'wires': [row(w) for w in wires]}, 'controls': controls, 'groups': [] if role_key else groups}
    for node in body["nodes"]:
        if node["id"] in visible and node["id"] not in roles.values() and node["id"] in keys:
            projection["body"]["roles"].append({"key":keys[node["id"]], "from":"new",
                **{k:deepcopy(node[k]) for k in ("title", "control_kind", "control_settings") if k in node}})
    return annotate(projection, body, parent, roles, scopes, keys, source=source, role_key=role_key, duty=duty)
