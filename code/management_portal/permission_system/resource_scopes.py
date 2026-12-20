"""User-scoped requirements for private Todo resource operations.

Only this registered type replaces the generic positive resource requirement.
The original instruction's explicit denies still veto the request. No caller
field can override the saved User, and nothing is cached across requests.
"""
from dataclasses import replace
from functools import lru_cache
import re
from collections.abc import Mapping
from management_common.principal.principal_core import actor_principal, validate_user_id
from .runtime_ports import resource_facts
from .requests import Request, RecordNotFound
from .scheme.compiler import Slot
from .scheme.vocabulary import TODO_RESOURCE_ARGUMENTS

_ID = re.compile(r"mailbox_todo_[0-9a-f]{12}\Z")


def resource_id(instruction, arguments):
    value = arguments.get(TODO_RESOURCE_ARGUMENTS.get(instruction, ""))
    if not isinstance(value, str):
        return ""
    root = value.split("/", 1)[0]
    return root if _ID.fullmatch(root) else ""


def applies(instruction, arguments):
    return bool(resource_id(instruction, arguments)) or (
        instruction in {"RegisterResource", "SearchResources"}
        and arguments.get("resource_type") == "mailbox_todo")


def targets(instruction, argument_sets):
    """One bounded owner query for all affected IDs in this permission batch."""
    identifiers = list(dict.fromkeys(filter(None, (resource_id(instruction, args) for args in argument_sets))))
    if not identifiers:
        return {}
    return resource_facts().todo_owners(identifiers)


@lru_cache(maxsize=1)
def _legacy_actions():
    # Schemes saved before the mapping existed inherit the published default.
    from .scheme.repository import builtin_documents
    return builtin_documents()["default"]["mailbox_todo_actions"]


def requests(instruction, arguments, caller, users, original, *, actions=None, scope="user"):
    creating = instruction == "RegisterResource" and arguments.get("resource_type") == "mailbox_todo"
    searching = instruction == "SearchResources" and arguments.get("resource_type") == "mailbox_todo"
    identifier = resource_id(instruction, arguments)
    if not creating and not searching and not identifier:
        return original
    principal = actor_principal(caller)
    if creating:
        fields = arguments.get("fields")
        if not isinstance(fields, Mapping):
            raise ValueError("Todo fields must be an object")
        user = resource_facts().todo_creation_user(caller, fields)
    elif searching:
        user = validate_user_id(arguments.get("user_id"))
    else:
        user = users.get(identifier)
        if user is None:
            raise RecordNotFound(identifier)
    if principal.kind == "user" and principal.id != user:
        if instruction in {"UpdateResource", "UnregisterResource"} or creating:
            raise PermissionError("只能管理本人待办")
        raise RecordNotFound(identifier or user)
    role = (actions if actions is not None else _legacy_actions())[instruction]
    # Account administration and personal resources can be separate R subtrees.
    # Old schemes still use the account, including their existing grants.
    from .fact_projection import personal_space
    target = personal_space(user) if scope == "personal_space" else user
    result = [Request(role, target, Slot(element=role, a=role), display_resource=identifier or user)]
    # The positive policy comes from the private domain; a deny on the original
    # instruction, shared scope, saved User or item remains authoritative.
    result.extend(replace(request, deny_only=True) for request in original)
    for request in original:
        for resource in dict.fromkeys((target, user)):
            result.append(Request(request.action, resource, request.slot, deny_only=True,
                                  display_resource=identifier or user))
    return list(dict.fromkeys(result))
