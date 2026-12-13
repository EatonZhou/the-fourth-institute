"""Organization-relative structure definitions and their binding at assembly."""
from ..family.task_ownership import task_owner
from copy import deepcopy
import re
from string import Template

from ..family.definition import FAMILY_ROUTER_SCRIPT, FAMILY_ROUTE_RELAY_SCRIPT
from .registry import TemplateError

# Defaults populate the editable duty title once. Views read that title from
# the recipe; Event names and runtime task guides keep their own semantics.
DUTY_TITLES = {
    'route': '门面收到消息后，将消息路由到最合适的成员处',
    'queue': '成员等待队列积压时，先整理待办，再按剩余工作安排分流或增员',
    'review': '回顾周期到期且期间有业务活动时，检查分工与近期活动，处理有依据的组织问题',
    'summary': '业务成员有待归纳的摘要时，归纳其阶段与长期认知并更新门面摘要',
    'recruit': 'Router 找不到合适承接者时，招募成员或调整分工，并把原请求交给确定的承接者',
    'route_review': '路由需要复核时，核对原请求与转交状态，必要时纠正同一请求的承接者',
    'recovery': '工作失败或接单阻塞时，核验故障并恢复原任务，保留取消和停止的决定',
    'organization': 'Family 初始化或名册变化时，核对分工是否完整、不重叠，并完成必要的交接或调整',
    'info_forward': '门面收到告知时，判断它与哪些成员有关，只向这些成员定向转告',
}


ORDER = {
    'router': ('route',),
    'steward': ('queue', 'summary', 'review', 'organization', 'info_forward',
                'recruit', 'route_review', 'recovery',),
    'organization': ('summary_registration',),
}
ORGANIZATION_TITLES = {
    'summary_registration': '成员做完一轮而没有登记工作摘要时，提醒该成员补登记',
}
DUTY_NAMES = {
    'route': '路由',
    'queue': '队列整理',
    'summary': '摘要归纳',
    'review': '周期回顾',
    'organization': '组织变化',
    'info_forward': '背景转达',
    'recruit': '招募承接',
    'route_review': '路由复核',
    'recovery': '故障恢复',
    'summary_registration': '摘要登记提醒',
}
RESIDENTS = ('facade', 'router', 'steward')
TOKEN = re.compile(r'\{\{organization\.([A-Za-z_][A-Za-z0-9_]*)\}\}')
WIRE_KINDS = {'route', 'watch', 'target', 'attach'}
HANDOFFS = (
    ('router','recruit','成员招募'),
    ('route_relay','recruit','成员招募'),
    ('route_relay','route_review','路由复核'),
)
PARAMETERS = {
    'route': (('goal','text','', '路由目标'), ('route_threshold','integer',60,'低置信度阈值')),
    'review': (('review_interval_seconds','integer',86400,'回顾间隔（秒）'),),
    'queue': (('queue_length_threshold','integer',1,'队列积压阈值'),),
}
CONTEXT_KEYS = {*RESIDENTS,'members','family_id','lineage_id','family_title','goal',
                'human_familizer_id','review_interval_seconds','route_threshold','recovery_members'}


def _catalog():
    recipes = {task: [] for tasks in ORDER.values() for task in tasks}
    recipes['route'] = [
        {'key': 'facade_inbox', 'kind': 'event_source', 'title': '门面收到消息',
         'config': {'event_type': 'resident.message_received'}},
        {'key': 'watch_facade', 'kind': 'watch', 'source': 'facade_inbox',
         'target': 'ref__facade', 'config': {}},
        {'key': 'router', 'kind': 'effect', 'title': 'Family Router',
         'config': {'script': FAMILY_ROUTER_SCRIPT, 'endpoints': []}},
        {'key': 'route_relay', 'kind': 'effect', 'title': '转交所选成员',
         'config': {'script': FAMILY_ROUTE_RELAY_SCRIPT, 'endpoints': []}},
        {'key': 'route', 'kind': 'route', 'source': 'facade_inbox', 'target': 'router',
         'config': {'parallel': True, 'invoke_profiles': {'effect': {'arguments': {
             'router': {'value': '{{organization.router}}'},
             'steward': {'value': '{{organization.steward}}'},
         }}}}},
        {'key': 'relay', 'kind': 'route', 'source': 'ref__router', 'target': 'route_relay',
         'config': {'parallel': True, 'invoke_profiles': {'effect': {'arguments': {
             'steward': {'value': '{{organization.steward}}'},
             'threshold': {'value': '{{organization.route_threshold}}'},
         }}}}},
    ]
    return recipes


def _body(holder, task, description, guide, prompt):
    rows = deepcopy(_catalog().get(task, []))
    resident = 'facade' if holder == 'organization' else holder
    keys = {row['key'] for row in rows}
    endpoints = {row[end] for row in rows for end in ('source','target') if end in row}
    resident_key = 'ref__' + resident
    bindings = []
    for key in sorted(endpoints - keys - {resident_key}):
        kind = ('resident' if key.removeprefix('ref__') in RESIDENTS else 'resident_set' if key == 'ref__members' else
                'wire' if key in {'route','relay'} else 'component')
        dependency=task_owner(key)
        bindings.append({'key':key,'kind':kind,
                         **({'holder':dependency[0],'duty':dependency[1]} if dependency else {})})
    duty = {'description':description,'category':'common'}
    if guide:
        duty['memory'] = {'level':'on_demand','prompt':guide}
    return {'roles':[{'key':resident_key,'from':'target','title':holder.title()}],
            'components':[row for row in rows if row['kind'] not in WIRE_KINDS],
            'wires':[row for row in rows if row['kind'] in WIRE_KINDS],
            'function_block':True, 'duty':duty,
            'organization':{'holder':holder,'task':task,'bindings':bindings,'prompt':prompt,
                **({'handoffs':[{'effect':effect,'holder':'steward','duty':receiver,'label':label}
                               for effect,receiver,label in HANDOFFS]} if task=='route' else {})}}


def definitions(holder):
    from ..family.tasks import TASKS

    for task in ORDER[holder]:
        if task in TASKS:
            title = DUTY_TITLES[task]
            _, _, _, guide, objective = TASKS[task]
            prompt = objective + '\n${facts}\n指南：${guide_path}（${guide_version}）'
        else:
            title, guide, prompt = ORGANIZATION_TITLES[task], '', ''
        draft=_body(holder,task,title,guide,prompt)
        specs=[{'name':name,'type':kind,'default':default,'description':label}
               for name,kind,default,label in PARAMETERS.get(task,())]
        yield {'key':task, 'title':DUTY_NAMES[task], 'parameters':specs, 'body':draft}


def family_choices(recipe, roles, organization):
    """Merge duty defaults, explicit organization overrides and application choices."""
    from .role_duties import duties
    from .values import parameters

    names = {'goal','route_threshold','review_interval_seconds'}
    entries = {entry['key']:entry for role in roles.values() for entry in duties(role['body'])}
    entries.update({item['body']['organization']['task']:{'parameter_specs':item['parameters']}
                    for item in organization})
    configured = recipe.get('duty_parameters',{})
    overrides = {}
    if not isinstance(configured,dict) or set(configured)-entries.keys():
        raise TemplateError('组织参数必须引用已选职责')
    for task,entry in entries.items():
        overrides[task] = parameters(entry['parameter_specs'],configured.get(task))
    selected = {name:value for params in overrides.values() for name,value in params.items() if name in names}
    selected.update({name:recipe[name] for name in names if name in recipe})
    return selected,overrides


def _resolve(value, context):
    if isinstance(value, dict):
        return {key: item if key == 'script' else _resolve(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, context) for item in value]
    if isinstance(value, str):
        match = TOKEN.fullmatch(value)
        if match:
            return deepcopy(context[match[1]])
        return TOKEN.sub(lambda found: str(context[found[1]]), value)
    return value


def context(body, block):
    from ..family.owners import recovery_contact
    family = block['family']
    return {**family, 'family_title':family['title'], 'family_id':block['id'],
            'lineage_id':body.get('lineage_id') or body.get('id'),
            'human_familizer_id':recovery_contact(family, body),
            'recovery_members':list(dict.fromkeys([family['facade'],family['steward'],family['router'],*family['members']]))}


def validate(body):
    relative = body['organization']
    if not isinstance(relative, dict) or set(relative) - {'holder','task','bindings','prompt','handoffs'} or not {'holder','task','bindings','prompt'} <= set(relative):
        raise TemplateError('组织职责须声明持有者、场景、相对绑定和触发提示词')
    holder, task = relative['holder'], relative['task']
    if holder not in ORDER or not isinstance(task, str) or (task not in ORDER[holder] and not re.fullmatch(r'duty_[0-9a-f]{12}', task)):
        raise TemplateError('职责场景与组织持有者不符')
    resident = 'facade' if holder == 'organization' else holder
    if not any(row['key'] == 'ref__'+resident and row['from'] == 'target' for row in body['roles']):
        raise TemplateError('组织职责须使用一个持有者空位及组织相对绑定')
    bindings = relative['bindings']
    default = _body(holder,task,'','','')['organization']
    permitted = {row['key']:row for row in default['bindings']}
    if not isinstance(bindings,list) or any(not isinstance(row,dict) or permitted.get(row.get('key'))!=row for row in bindings):
        raise TemplateError('职责包含无法在本组织解析的引用')
    handoffs = relative.get('handoffs', [])
    if not isinstance(handoffs,list) or any(link not in default.get('handoffs',[]) for link in handoffs):
        raise TemplateError('职责交接必须引用当前路由 Effect 与接收职责')
    try:
        prompt=relative['prompt']
        Template(prompt).substitute(facts='', guide_path='', guide_version='')
        if holder!='organization' and 'facts' not in Template(prompt).get_identifiers():
            raise ValueError('facts')
    except (TypeError, ValueError, KeyError) as exc:
        raise TemplateError('触发提示词必须显式使用 facts；支持 guide_path 和 guide_version') from exc
    canonical = {row['key']:row for row in _catalog().get(task, [])}
    for row in body['components']+body['wires']:
        baseline=canonical.get(row['key'],{})
        for field in ('order','requires_members','occurrence'):
            if field in baseline:
                row[field]=baseline[field]
            else:
                row.pop(field,None)
    return {row['key'] for row in bindings}


def validate_composition(roles, organization):
    """Resolve declared dependencies before the Family creates any objects."""
    from .role_duties import duties

    sources={(holder,entry['key']):entry['structure']
             for holder,source in roles.items() for entry in duties(source['body'])}
    sources.update({('organization',source['body']['organization']['task']):source['body'] for source in organization})
    validate_dependencies(sources)


def validate_dependencies(sources, selected=None):
    for identity,structure in sources.items():
        if selected is not None and identity != selected:
            continue
        relative=structure['organization']
        used={row[end] for row in structure['wires'] for end in ('source','target')}
        for bind in relative['bindings']:
            if 'duty' not in bind or bind['key'] not in used:
                continue
            source=sources.get((bind['holder'],bind['duty']))
            if not source or not any(part['key']==bind['key'] for part in source['components']+source['wires']):
                raise TemplateError(f"职责 {relative['task']} 缺少引用元素 {bind['holder']}/{bind['duty']}/{bind['key']}")
        for link in relative.get('handoffs',[]):
            if not any(part['key']==link['effect'] and part['kind']=='effect' for part in structure['components']):
                raise TemplateError(f"职责 {relative['task']} 缺少交接 Effect {link['effect']}")
            if (link['holder'],link['duty']) not in sources:
                raise TemplateError(f"职责 {relative['task']} 缺少接收职责 {link['holder']}/{link['duty']}")


def bind_local_members(body, parent, members):
    """Bind each local role once, when its duty is installed; reconciliation only reads the binding."""
    from ..family.roles import role_blocks, duties, organization_duties

    children = [d for role in role_blocks(body, parent) for d in duties(body, role)]
    children.extend(organization_duties(body, parent))
    for child in children:
        parameters = child["duty"]["parameters"]
        snapshot = parameters.get("family_structure", {})
        for spec in snapshot.get("roles", []):
            key = spec["key"]
            if key.startswith("ref__"):
                continue
            bindings = parameters.setdefault("local_roles", {})
            if key in bindings:
                continue
            if spec["from"] == "target":
                bindings[key] = child["duty"]["holder_id"]
                continue
            position = snapshot.get("layout", {}).get(key, {})
            placed = {**spec, **{axis:position[axis] for axis in ("x", "y") if axis in position}}
            rid = members.add(body, parameters["family_task"] + "/" + key, placed)
            bindings[key] = rid
            child["elements"].append({"kind":"resident", "id":rid, "key":key})


def emit(body, block, put):
    """Place stored declarations in the Family, using its current bindings."""
    from ..family.definition import has_independent_review
    from ..family.roles import role_blocks, duties
    from .values import render

    bound = context(body, block)
    recipes = dict(_catalog())
    definitions = {}
    children = [d for role in role_blocks(body, block) for d in duties(body, role)]
    children.extend(b for b in body['function_blocks'] if b['id'] in block['family'].get('duty_bindings', {}).values())
    for child in children:
        parameters = child['duty']['parameters']
        snapshot = parameters.get('family_structure')
        if snapshot:
            task = parameters['family_task']
            if task in {'recovery','review','summary','queue','role_intake_assurance','summary_registration'}:
                # Retired native implementations are never reinstalled. User-authored
                # extensions use fresh local keys independent of the retired rows.
                recipes[task] = [row for row in snapshot['components'] + snapshot['wires']
                                 if row['key'].startswith('part_')]
            else:
                recipes[task] = snapshot['components'] + snapshot['wires']
            definitions[task] = (child, snapshot['organization']['holder'], parameters.get('family_arguments',{}),
                                 parameters.get('standalone_arguments',False))
    rows = [(task,row) for task,recipe in recipes.items() for row in recipe]
    prior = {entry['key']: entry['id'] for entry in block['elements'] if entry.get('key')}
    independent = has_independent_review(block['family'])
    pending = []
    for task, row in sorted(rows, key=lambda pair:pair[1].get('order', 1000)):
        if independent and task=='review' and not row['key'].startswith('part_'):
            continue
        if row.get('requires_members') and not bound['members'] and not (independent and task=='summary_registration'):
            continue
        occurrence = row.get('occurrence')
        values = bound['members'] if occurrence=='member' else [bound[occurrence] if occurrence else None]
        for identity in values:
            definition=definitions.get(task)
            configured={**bound,**definition[2]} if definition and definition[3] else bound
            fields={key:_resolve(value,configured) for key,value in row.items()
                    if key not in {'key','kind','order','requires_members','occurrence'}}
            if definition:
                child, role, arguments, _ = definition
                role = 'facade' if role=='organization' else role
                roles = {'ref__'+role:{'id':child['duty']['holder_id'],'title':role.title()}}
                roles.update({key:{"id":rid, "title":key} for key,rid in child['duty']['parameters'].get('local_roles', {}).items()})
                fields = render(fields,arguments,roles=roles,lineage_id=bound['lineage_id'],title=child['title'])
            endpoints = {}
            for field in ('source','target'):
                local=fields.get(field)
                if local=='ref__members' and occurrence=='member':
                    fields[field]=identity
                elif local and local.startswith('ref__') and local[5:] in RESIDENTS:
                    fields[field]=bound[local[5:]]
                elif definition and local in roles:
                    fields[field]=roles[local]['id']
                elif local:
                    endpoints[field]=local
            key=row['key'].partition('__')[0]+':'+identity if identity else row['key']
            pending.append((key,row['kind'],fields,endpoints))

    while pending:
        deferred=[]
        for key,kind,fields,endpoints in pending:
            if any(endpoint not in prior for endpoint in endpoints.values()):
                deferred.append((key,kind,fields,endpoints))
                continue
            fields.update({name:prior[endpoint] for name,endpoint in endpoints.items()})
            prior[key]=put(key,kind,**fields)
        if len(deferred)==len(pending):
            missing=next(endpoint for endpoint in deferred[0][3].values() if endpoint not in prior)
            raise TemplateError('职责的组织相对引用未绑定：'+missing)
        pending=deferred
