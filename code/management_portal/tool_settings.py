"""Tool settings project the existing Resident configuration, without a second registry."""
from __future__ import annotations

from .hatg.contracts import InstructionCall, InstructionContext, invalid


def _resident_id(value):
    import re
    if not isinstance(value, str) or not re.fullmatch(r"resident_[0-9a-f]{12}", value):
        raise invalid("请选择一个有效的 Resident")
    return value


def _call(name, arguments, context):
    from .hatg import routing
    return routing.execute(InstructionCall(name, arguments), context).raise_for_error()


def _can_edit(caller, resident_id):
    from . import permission_system
    return permission_system.allows(caller, 'UpdateResidentSettings', {'resident_id': resident_id})


def view(context: InstructionContext, resident_id=None):
    from .execution.resident_capability_settings import desired_capability_config
    result = {}
    if resident_id is None:
        return result
    resident_id = _resident_id(resident_id)
    stored = _call('GetResidentSettings', {'resident_id': resident_id}, context)
    runtime_id = stored['runtime_settings_resident_id']
    config = desired_capability_config(stored['settings'])
    result['resident'] = {'resident_id': resident_id, 'title': resident_id,
        'runtime_settings_resident_id': runtime_id,
        'runtime_settings_access': stored['runtime_settings_access'],
        'settings_revision': stored['settings_revision'], 'capability_config': config,
        'always_provided_tools': stored['always_provided_tools'],
        'can_edit': bool(runtime_id) and _can_edit(context.caller, runtime_id),
        'application': stored.get('application', {})}
    result['missing_tool_refs'] = stored['missing_tool_refs']
    return result


def save(context, payload):
    from .execution.resident_capability_settings import normalize_capability_config
    if not isinstance(payload, dict) or set(payload) != {'resident_id', 'expected_revision', 'capability_config'}:
        raise invalid('保存需要 Resident、读取版本和工具配置')
    resident_id = _resident_id(payload['resident_id'])
    if not isinstance(payload['expected_revision'], str) or not payload['expected_revision']:
        raise invalid('请先读取当前工具配置再保存')
    config = normalize_capability_config(payload['capability_config'])
    return _call('UpdateResidentSettings', {'resident_id': resident_id,
        'expected_revision': payload['expected_revision'], 'changes': {'capability_config': config}}, context)

