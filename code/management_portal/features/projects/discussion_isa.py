"""Web instruction for the current actor's Project discussions."""
from typing import Any

from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.kernel import Invocation


def get_project_discussions(inv: Invocation) -> dict[str, Any]:
    """Read the actor's current private discussion bindings through live ACLs."""
    from management_portal.web import project_resource_discussions
    from management_portal.resources import get_resource_service

    project_id = inv.argument("project_id")
    offset = inv.argument("offset")
    if offset is None:
        offset = 0
    try:
        return project_resource_discussions.list_discussions(
            get_resource_service(), inv.caller, project_id, offset=offset,
        )
    except PermissionError as exc:
        raise InstructionError("instruction.forbidden", str(exc)) from exc
    except (KeyError, FileNotFoundError) as exc:
        raise not_found(str(exc)) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc


HANDLERS = {"GetProjectDiscussions": get_project_discussions}
