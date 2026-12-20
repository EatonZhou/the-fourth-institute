"""Project account actions available to the caller for each user row."""
from typing import Any


def with_user_allows(actor: str, users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each user row says whether its edit button may call UpdateUser for this caller."""
    from management_portal import permission_system

    editable = permission_system.permitted_ids(actor, "UpdateUser", "user_id",
                                               [str(user.get("username") or "") for user in users])
    status = permission_system.allows(actor, "UpdateUserStatus", {})
    category = permission_system.allows(actor, "UpdateUserCategory", {})
    return [{**user, "allows": {"UpdateUser": str(user.get("username") or "") in editable,
                               "UpdateUserStatus": status,
                               "UpdateUserCategory": category}} for user in users]
