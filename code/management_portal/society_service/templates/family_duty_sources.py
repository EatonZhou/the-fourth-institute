"""Organization-relative structure definitions and their binding at assembly."""
from copy import deepcopy
from functools import lru_cache
import re
from string import Template

from .registry import TemplateError, template_id

ORDER = {
    'router': ('route',),
    'steward': ('queue', 'summary', 'review', 'organization', 'info_forward',
                'recruit', 'route_review', 'recovery', 'quota'),
    'organization': ('summary_registration', 'role_intake_assurance'),
}
ORGANIZATION_TITLES = {
    'summary_registration': '成员做完一轮而没有登记工作摘要时，提醒该成员补登记',
    'role_intake_assurance': '门面开放期间 Router 或 Steward 关闭接单时，自动重新打开，保证门面请求始终有人承接',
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
    'quota': '额度调度',
    'summary_registration': '摘要登记提醒',
    'role_intake_assurance': '角色接单保障',
}
RESIDENTS = ('facade', 'router', 'steward')
TOKEN = re.compile(r'\{\{organization\.([A-Za-z_][A-Za-z0-9_]*)\}\}')
WIRE_KINDS = {'route', 'watch', 'target', 'attach'}
HANDOFFS = (
    ('router','recruit','成员招募'), ('router','quota','额度复核'),
    ('route_relay','recruit','成员招募'), ('route_relay','quota','额度复核'),
    ('route_relay','route_review','路由复核'),
)
PARAMETERS = {
    'route': (('goal','text','', '路由目标'), ('route_threshold','integer',60,'低置信度阈值')),
    'review': (('review_interval_seconds','integer',86400,'回顾间隔（秒）'),),
    'queue': (('queue_length_threshold','integer',1,'队列积压阈值'),),
}
CONTEXT_KEYS = {*RESIDENTS,'members','family_id','lineage_id','family_title','goal',
                'human_familizer_id','review_interval_seconds','route_threshold','recovery_members'}


def builtin_key(task):
    # Reuse the independently installed review's stable resource.
    return 'family_review' if task == 'review' else 'family_duty_' + task


def references(holder):
    return [template_id(builtin_key(task)) for task in ORDER[holder]]


def resolve_organization(refs):
    from .persistence import get_persisted
    result, seen = [], set()
    for identity in refs:
        try:
            item=get_persisted(identity)
        except KeyError as error:
            raise TemplateError('引用的组织职责模板不存在：'+identity) from error
        metadata=item['body'].get('organization',{})
        if item['kind']!='structure' or metadata.get('holder')!='organization' or metadata['task'] in seen:
            raise TemplateError('组织职责引用必须指向不同的组织职责模板')
        seen.add(metadata['task'])
        result.append(item)
    return result


def task_owner(key):
    if key in {'facade_inbox', 'watch_facade', 'route_relay', 'relay'}:
        return 'router', 'route'
    if key in {'member_done', 'summary_check', 'check_summary'} or key.startswith('watch_member_done:'):
        return 'organization', 'summary_registration'
    if key in {'recovery_timer', 'role_intake', 'role_availability', 'check_role_intake',
               'recheck_role_availability'} or key.startswith('watch_role_intake:'):
        return 'organization', 'role_intake_assurance'
    from ..family.roles import owner
    return owner(key)


def _capture(members):
    from .family_reconcile import declare_family_program, values

    variables = {name: '__context_' + name + '__' for name in (
        *RESIDENTS, 'member', 'family_id', 'lineage_id', 'family_title', 'goal', 'human_familizer_id')}
    family = {
        **values({}), **{name: variables[name] for name in RESIDENTS},
        'title': variables['family_title'], 'goal': variables['goal'],
        'human_familizer_id': variables['human_familizer_id'],
        'review_interval_seconds': 173281, 'route_threshold': 73,
        'members': [variables['member']] if members else [],
    }
    rows = []

    def collect(key, kind, **fields):
        rows.append((key, kind, fields))
        return key

    declare_family_program({'lineage_id': variables['lineage_id']},
                           {'id': variables['family_id'], 'family': family}, collect)
    return variables, rows


def _encode(value, variables):
    def token(name):
        return '{{organization.' + name + '}}'

    if isinstance(value, dict):
        return {key: val if key == 'script' else _encode(val, variables) for key, val in value.items()}
    if isinstance(value, list):
        if value == [variables['member']]:
            return token('members')
        if value == [variables[name] for name in ('facade', 'steward', 'router', 'member')]:
            return token('recovery_members')
        return [_encode(item, variables) for item in value]
    if type(value) is int and value in (173281, 73):
        return token('review_interval_seconds' if value == 173281 else 'route_threshold')
    if isinstance(value, str):
        for name, marker in variables.items():
            value = value.replace(marker, token(name))
    return value


@lru_cache(maxsize=1)
def _catalog():
    variables, actual = _capture(True)
    _, empty = _capture(False)
    always = {key for key, _, _ in empty}
    output = {key: [] for values in ORDER.values() for key in values}
    for order, (key, kind, original) in enumerate(actual):
        owner = task_owner(key)
        if owner is None:
            raise RuntimeError('Family declaration has no duty: ' + key)
        task = owner[1]
        base, sep, suffix = key.partition(':')
        relative = {value: name for name, value in variables.items()}
        suffix_key = relative.get(suffix) if sep else None
        fields = _encode(original, variables)
        for endpoint in ('source', 'target'):
            raw = original.get(endpoint)
            if raw in relative:
                fields[endpoint] = 'ref__members' if relative[raw] == 'member' else 'ref__' + relative[raw]
        output[task].append({'key': base + ('__' + suffix_key if suffix_key else ''),
            'kind': kind, **fields, 'order': order,
            **({'occurrence': suffix_key} if suffix_key else {}),
            **({'requires_members': True} if key not in always and suffix_key != 'member' else {})})
    return output


def _body(holder, task, description, guide, prompt):
    rows = deepcopy(_catalog()[task])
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
            'match':[], 'function_block':True, 'duty':duty,
            'organization':{'holder':holder,'task':task,'bindings':bindings,'prompt':prompt,
                **({'handoffs':[{'effect':effect,'holder':'steward','duty':receiver,'label':label}
                               for effect,receiver,label in HANDOFFS]} if task=='route' else {})}}


def definitions():
    from ..family.tasks import TASKS
    from .role_recipes import DUTY_TITLES

    for holder, order in ORDER.items():
        for task in order:
            if task in TASKS:
                title = DUTY_TITLES[task]
                _, _, _, guide, objective = TASKS[task]
                prompt = objective + '\n${facts}\n指南：${guide_path}（${guide_version}）'
            else:
                title, guide, prompt = ORGANIZATION_TITLES[task], '', ''
            key = builtin_key(task)
            draft=_body(holder,task,title,guide,prompt)
            specs=[{'name':name,'type':kind,'default':default,'description':label}
                   for name,kind,default,label in PARAMETERS.get(task,())]
            if task=='queue':
                draft['components'][0]['config']['queue_length_threshold']='{{param.queue_length_threshold}}'
            yield {'template_id':template_id(key), 'builtin_key':key, 'kind':'structure','category':'structure',
                   'title':DUTY_NAMES[task],'description':title,
                   'targets':['resident'],'parameters':specs,'body':draft}


def family_choices(recipe, roles, organization):
    """Merge duty defaults, explicit organization overrides and application choices."""
    from .role_recipes import duties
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
    family = block['family']
    return {**family, 'family_title':family['title'], 'family_id':block['id'],
            'lineage_id':body.get('lineage_id') or body.get('id'),
            'human_familizer_id':family.get('human_familizer_id') or '',
            'recovery_members':list(dict.fromkeys([family['facade'],family['steward'],family['router'],*family['members']]))}


def validate(body):
    relative = body['organization']
    if not isinstance(relative, dict) or set(relative) - {'holder','task','bindings','prompt','handoffs'} or not {'holder','task','bindings','prompt'} <= set(relative):
        raise TemplateError('组织职责须声明持有者、场景、相对绑定和触发提示词')
    holder, task = relative['holder'], relative['task']
    if holder not in ORDER or task not in ORDER[holder]:
        raise TemplateError('职责场景与组织持有者不符')
    resident = 'facade' if holder == 'organization' else holder
    if [(row['key'],row['from']) for row in body['roles']] != [('ref__'+resident,'target')] or body['match']:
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
    canonical = {row['key']:row for row in _catalog()[task]}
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
    from .role_recipes import duties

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


def standalone(ctx, *, dry_run):
    from ..family import role_composition as family_role_composition, roles as family_roles; from ..lineage import graph_edits as lineage_graph_edits
    from .family_reconcile import reconcile_in_body
    from .registry import result

    targets=ctx.target['resident_ids']
    if len(targets)!=1:
        raise TemplateError('请选择组织范围内唯一的职责持有者')
    source=ctx.template
    relative=source['body']['organization']
    holder,task=relative['holder'],relative['task']
    key='facade' if holder=='organization' else holder

    def edit(body):
        parent=next((row for row in body['function_blocks'] if row.get('family',{}).get(key)==targets[0]),None)
        if not parent or parent['family'].get('personal_ama_id'):
            raise TemplateError('职责需要绑定普通 Family 的对应持有者')
        if task=='review':
            from ..family.definition import find_review_duty
            if find_review_duty(body,parent):
                raise TemplateError('此 Family 已安装周期组织回顾；请编辑或先撤下现有职责')
        children = [d for role in family_roles.role_blocks(body,parent) for d in family_roles.duties(body,role)]
        children.extend(family_roles.organization_duties(body,parent))
        sources = {}
        for child in children:
            structure=child['duty']['parameters'].get('family_structure')
            if structure:
                metadata=structure['organization']
                sources[(metadata['holder'],metadata['task'])]=structure
        sources[(holder,task)]=source['body']
        validate_dependencies(sources,(holder,task))
        if holder=='organization':
            block=family_role_composition.install_organization_duty(body,parent,source,ctx.actor,ctx.parameters)
        else:
            role=next((row for row in family_roles.role_blocks(body,parent) if row['role']['key']==holder),None)
            if not role:
                raise TemplateError('请先安装对应角色')
            block=family_role_composition.install_source_duty(body,parent,role,source,ctx.actor,ctx.parameters)
        reconcile_in_body(body,parent,ctx.actor,installing=True)
        return block['id']

    _,bid=lineage_graph_edits.commit_lineage_edit(ctx.lineage_id,ctx.actor,edit,
        reason='施加组织相对职责',dry_run=dry_run)
    return result('预览施加职责' if dry_run else '已施加职责',function_block_ids=[] if dry_run else [bid],
                  preview=[{'title':source['title'],'summary':task}] if dry_run else [])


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
            recipes[task] = snapshot['components'] + snapshot['wires']
            definitions[task] = (child, snapshot['organization']['holder'], parameters.get('family_arguments',{}),
                                 parameters.get('standalone_arguments',False))
    rows = [(task,row) for task,recipe in recipes.items() for row in recipe]
    prior = {entry['key']:entry['id'] for entry in block['elements']}
    independent = has_independent_review(block['family'])
    pending = []
    for task, row in sorted(rows, key=lambda pair:pair[1].get('order', 1000)):
        if independent and task=='review':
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
                fields = render(fields,arguments,roles=roles,lineage_id=bound['lineage_id'],title=child['title'])
            endpoints = {}
            for field in ('source','target'):
                local=fields.get(field)
                if local=='ref__members' and occurrence=='member':
                    fields[field]=identity
                elif local and local.startswith('ref__') and local[5:] in RESIDENTS:
                    fields[field]=bound[local[5:]]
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
