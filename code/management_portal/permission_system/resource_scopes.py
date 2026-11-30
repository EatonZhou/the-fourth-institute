"""User-scoped requirements for private Todo resource operations.

Only this registered type replaces the generic positive resource requirement.
The original instruction's explicit denies still veto the request. No caller
field can override the saved User, and nothing is cached across requests.
"""
from dataclasses import replace
import re
from collections.abc import Mapping
from management_common.principal.principal_core import actor_principal, validate_user_id
from .requests import Request, RecordNotFound
from .scheme.compiler import Slot

_ID = re.compile(r"mailbox_todo_[0-9a-f]{12}\Z")
_RESOURCE_ARGUMENT = {"ResolveResource": "address", "ReadResource": "address",
                      "UpdateResource": "resource_id", "UnregisterResource": "resource_id"}


def resource_id(instruction, arguments):
    value = arguments.get(_RESOURCE_ARGUMENT.get(instruction, ""))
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
    from management_portal.resources.providers.mailbox_todo import permission_users
    return permission_users(identifiers)


def requests(instruction, arguments, caller, users, original):
    creating = instruction == "RegisterResource" and arguments.get("resource_type") == "mailbox_todo"
    searching = instruction == "SearchResources" and arguments.get("resource_type") == "mailbox_todo"
    identifier = resource_id(instruction, arguments)
    if not creating and not searching and not identifier:
        return original
    principal = actor_principal(caller)
    if creating:
        from management_portal.resources.providers.mailbox_todo import creation_user
        fields = arguments.get("fields")
        if not isinstance(fields, Mapping):
            raise ValueError("Todo fields must be an object")
        user = creation_user(caller, fields)
    elif searching:
        user = validate_user_id(arguments.get("user_id"))
    else:
        user = users.get(identifier)
        if user is None:
            raise RecordNotFound(identifier)
    changes = arguments.get("changes")
    ordering = instruction == "UpdateResource" and isinstance(changes, Mapping) and "order" in changes
    self_only = instruction == "UnregisterResource" or ordering
    if principal.kind == "user":
        if principal.id != user:
            if instruction in {"UpdateResource", "UnregisterResource"}:
                raise PermissionError("只能管理本人待办")
            # Reads hide the existence of another User's private identity.
            raise RecordNotFound(identifier or user)
    elif principal.kind != "resident" or self_only:
        raise PermissionError("Todo deletion and ordering require the owning User")
    role, target = ("@free", "@portal") if creating else ("@admin", user)
    result = [Request(role, target, Slot(element=role, a=role), display_resource=identifier or user)]
    # The positive policy comes from the private domain; a deny on the original
    # instruction, shared scope, saved User or item remains authoritative.
    result.extend(replace(request, deny_only=True) for request in original)
    for request in original:
        result.append(Request(request.action, user, request.slot, deny_only=True,
                              display_resource=identifier or user))
    return list(dict.fromkeys(result))
