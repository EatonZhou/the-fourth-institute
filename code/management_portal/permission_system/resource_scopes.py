"""User-scoped requirements for private resource operations.

A matched scope replaces the generic positive resource requirement.
The original instruction's explicit denies still veto the request. No caller
field can override the saved User, and nothing is cached across requests.
"""
from dataclasses import replace

from management_common.principal.principal_core import actor_principal

from .fact_projection import personal_space
from .requests import Request, RecordNotFound
from .runtime_ports import resource_facts
from .scheme.compiler import Slot, user_scope_action
from .scheme.vocabulary import PERSONAL_SPACE, USER_SCOPED_OPERATIONS


def _reader(instruction):
    if instruction in USER_SCOPED_OPERATIONS:
        return resource_facts().user_scopes(instruction)
    return None


def applies(instruction, arguments):
    reader = _reader(instruction)
    return reader is not None and reader.identify(arguments) is not None


def applies_to_items(instruction, parameter, items):
    reader = _reader(instruction)
    return reader is not None and any(
        (scope := reader.identify({parameter: item})) and scope.resource_id for item in items
    )


def bind(instruction, argument_sets, caller, policy, make_requests):
    """Batch saved owners once. Bind the policy anew on each scheme reload."""
    reader = _reader(instruction)
    if reader is None:
        return make_requests
    scopes = (reader.identify(args) for args in argument_sets)
    identifiers = list(dict.fromkeys(s.resource_id for s in scopes if s and s.resource_id))
    users = reader.owners(identifiers) if identifiers else {}

    def build(args):
        original = make_requests(args)
        scope = reader.identify(args)
        if scope is None:
            return original
        identifier = scope.resource_id
        user = scope.recipient(caller) if scope.recipient else users.get(identifier)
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
    role, target_kind = user_scope_action(policy, instruction)
    target = personal_space(user) if target_kind == PERSONAL_SPACE else user
    result = [Request(role, target, Slot(element=role, a=role), display_resource=identifier or user)]
    # Positive policy comes from the private domain. Keep explicit denies on
    # the original target, the selected scope and the saved User.
    result.extend(replace(request, deny_only=True) for request in original)
    for request in original:
        for resource in dict.fromkeys((target, user)):
            result.append(Request(request.action, resource, request.slot, deny_only=True,
                                  display_resource=identifier or user))
    return list(dict.fromkeys(result))
