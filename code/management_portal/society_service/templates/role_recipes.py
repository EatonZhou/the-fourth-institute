"""The two Family role recipes, composed from the existing duty/memory owners.

A role has one Resident. Family-bound triggers keep using the platform's
existing delivery protocol; neither a recipe nor its snapshot grants rights.
"""
from copy import deepcopy

from .persistence import get_persisted
from .registry import TemplateError, template_id

KEYS = ('router', 'steward')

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
    'quota': '承接成员额度不足时，按有效换号策略安排可用执行者继续原任务',
    'organization': 'Family 初始化或名册变化时，核对分工是否完整、不重叠，并完成必要的交接或调整',
    'info_forward': '门面收到告知时，判断它与哪些成员有关，只向这些成员定向转告',
}


def references():
    return {key: template_id('family_role_' + key) for key in KEYS}


def definition(key):
    from .family_duty_sources import references as duty_references
    identity = ('为当前原请求选择承接者；只按需读取候选资料，不执行业务正文。' if key == 'router' else
                '维护所属 Family 的分工、业务成员摘要与故障恢复；不另造原业务请求。')
    return {'role_key': key, 'resident': {},
            'memories': [{'key': 'identity', 'level': 'session', 'prompt': identity}],
            'duties': duty_references(key)}


def duties(body, lookup=get_persisted):
    from .values import parameters

    snapshots = body.get('duty_snapshots', {})
    result, tasks = [], set()
    for identity in body['duties']:
        try:
            item = snapshots.get(identity) or lookup(identity)
        except KeyError as error:
            raise TemplateError('引用的职责模板不存在：'+identity) from error
        structure = item['body']
        owner = structure.get('organization', {})
        task = owner.get('task')
        if item['kind'] != 'structure' or owner.get('holder') != body['role_key'] or task in tasks:
            raise TemplateError('角色引用的职责须属于该持有者，且场景唯一')
        tasks.add(task)
        result.append({'key': task, 'title': structure['duty']['description'],
                       'guide': structure['duty'].get('memory', {}).get('prompt', ''),
                       'prompt': owner['prompt'], 'template_id':identity,
                       'version':item['version'], 'structure':deepcopy(structure),
                       'parameter_specs':deepcopy(item['parameters']),
                       'arguments':parameters(item['parameters'],None)})
    return result


def resolve(refs):
    if set(refs) - set(KEYS):
        raise TemplateError('Family 仅接受 Router 和 Steward 角色引用')
    resolved = {}
    for key, identity in refs.items():
        try:
            item = get_persisted(identity)
        except KeyError as error:
            raise TemplateError('引用的角色模板不存在：'+identity) from error
        if item['kind'] != 'role' or item['body']['role_key'] != key:
            raise TemplateError('Family 角色引用与角色类型不符')
        resolved[key] = {'template_id': identity, 'version': item['version'], 'body': deepcopy(item['body'])}
    return resolved
