"""Web instruction for the current actor's Project discussions."""
from typing import Any

from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.declarations import page_arguments, offset_cursor
from management_portal.hatg.kernel import Invocation


def get_project_discussions(inv: Invocation) -> dict[str, Any]:
    """Read the actor's current private discussion bindings through live ACLs."""
    from management_portal.web import project_resource_discussions
    from management_portal.resources import get_resource_service

    project_id = inv.argument("project_id")
    args = page_arguments(inv.arguments)
    offset = args.get("offset", 0)
    limit = args.get("limit", 50)
    try:
        page = project_resource_discussions.list_discussions(
            get_resource_service(), inv.caller, project_id, offset=offset,
        )
        items = page["items"][:limit]
        result = {**page, "items": items, "limit": limit}
        if items and offset + len(items) < page["total"]:
            result["next_cursor"] = offset_cursor(offset + len(items))
        return result
    except PermissionError as exc:
        raise InstructionError("instruction.forbidden", str(exc)) from exc
    except (KeyError, FileNotFoundError) as exc:
        raise not_found(str(exc)) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc


HANDLERS = {"GetProjectDiscussions": get_project_discussions}
