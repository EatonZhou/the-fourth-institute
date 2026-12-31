"""The two Family role recipes, composed from the existing duty/memory owners.

A role has one Resident. Family-bound triggers keep using the platform's
existing delivery protocol; neither a recipe nor its snapshot grants rights.
"""
from .role_duties import duties
from .family_duty_sources import DUTY_TITLES as DUTY_TITLES, definitions
from copy import deepcopy

from .persistence import get_persisted
from .registry import TemplateError, template_id

KEYS = ('router', 'steward')

def references():
    return {key: template_id('family_role_' + key) for key in KEYS}


def definition(key):
    identity = ('为当前原请求选择承接者；只按需读取候选资料，不执行业务正文。' if key == 'router' else
                '维护所属 Family 的分工、业务成员摘要与故障恢复；不另造原业务请求。')
    return {'role_key': key, 'resident': {},
            'memories': [{'key': 'identity', 'level': 'session', 'prompt': identity}],
            'duties': list(definitions(key))}




def resolve(refs, orders=None, lookup=None, *, versions=None):
    if set(refs) - set(KEYS):
        raise TemplateError('Family 仅接受 Router 和 Steward 角色引用')
    orders = orders or {}
    if not isinstance(orders, dict) or set(orders) - set(refs):
        raise TemplateError('职责顺序必须属于 Family 引用的角色')
    resolved = {}
    for key, identity in refs.items():
        try:
            if versions is not None:
                if not versions.get(key):
                    raise TemplateError(f'角色模板缺少固定版本：{key}，请检查模板依赖')
                from .persistence import get_dependency
                item = get_dependency(identity, versions[key])
            else:
                item = (lookup or get_persisted)(identity)
        except KeyError as error:
            raise TemplateError('引用的角色模板不存在：'+identity) from error
        if item['kind'] != 'role' or item['body']['role_key'] != key:
            raise TemplateError('Family 角色引用与角色类型不符')
        body = deepcopy(item['body'])
        if key in orders:
            edit = orders[key]
            if not isinstance(edit,dict) or edit.get('version') != item['version']:
                raise TemplateError('角色模板已变化，请重新打开')
            keys = edit.get('keys')
            by_key = {entry['key']:entry for entry in body['duties']}
            if not isinstance(keys,list) or any(not isinstance(k,str) or k not in by_key for k in keys) or len(set(keys)) != len(keys):
                raise TemplateError('职责顺序只能包含角色现有职责的唯一 key')
            body['duties'] = [by_key[k] for k in keys]
        resolved[key] = {'template_id': identity, 'version': item['version'], 'body': body}
    return resolved
