"""User-scoped requirements for private Todo resource operations.

Only this registered type replaces the generic positive resource requirement.
The original instruction's explicit denies still veto the request. No caller
field can override the saved User, and nothing is cached across requests.
"""
from dataclasses import replace

from management_common.principal.principal_core import actor_principal

from .fact_projection import personal_space
from .requests import Request, RecordNotFound
from .runtime_ports import resource_facts
from .scheme.compiler import Slot
from .scheme.vocabulary import PERSONAL_SPACE, TODO_OPERATIONS


def applies(instruction, arguments):
    return instruction in TODO_OPERATIONS and resource_facts().todo_subject(instruction, arguments) is not None


def applies_to_items(instruction, parameter, items):
    if instruction not in TODO_OPERATIONS:
        return False
    identify = resource_facts().todo_subject
    return any((subject := identify(instruction, {parameter: item})) and subject.resource_id for item in items)


def bind(instruction, argument_sets, caller, policy, make_requests):
    """Batch saved owners once. Bind the policy anew on each scheme reload."""
    if instruction not in TODO_OPERATIONS:
        return make_requests
    facts = resource_facts()
    subjects = (facts.todo_subject(instruction, args) for args in argument_sets)
    identifiers = list(dict.fromkeys(s.resource_id for s in subjects if s and s.resource_id))
    users = facts.todo_owners(identifiers) if identifiers else {}

    def build(args):
        original = make_requests(args)
        subject = facts.todo_subject(instruction, args)
        if subject is None:
            return original
        identifier = subject.resource_id
        user = subject.recipient(caller) if subject.recipient else users.get(identifier)
        if user is None:
            raise RecordNotFound(identifier)
        return _requirements(instruction, caller, policy, original, identifier, user)

    return build


def _requirements(instruction, caller, policy, original, identifier, user):
    principal = actor_principal(caller)
    if principal.kind == "user" and principal.id != user:
        if instruction in {"UpdateResource", "UnregisterResource", "RegisterResource"}:
            raise PermissionError("只能管理本人待办")
        raise RecordNotFound(identifier or user)
    actions = policy.get("mailbox_todo_actions")
    if actions is None:
        raise PermissionError("权限方案未声明待办操作")
    role = actions[instruction]
    target = personal_space(user) if policy.get("mailbox_todo_scope", "user") == PERSONAL_SPACE else user
    result = [Request(role, target, Slot(element=role, a=role), display_resource=identifier or user)]
    # Positive policy comes from the private domain. Keep explicit denies on
    # the original target, the selected scope and the saved User.
    result.extend(replace(request, deny_only=True) for request in original)
    for request in original:
        for resource in dict.fromkeys((target, user)):
            result.append(Request(request.action, resource, request.slot, deny_only=True,
                                  display_resource=identifier or user))
    return list(dict.fromkeys(result))
