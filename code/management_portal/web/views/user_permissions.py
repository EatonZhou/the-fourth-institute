"""Project account actions available to the caller for each user row."""
from typing import Any


def with_user_allows(actor: str, users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each user row says whether its edit button may call UpdateUser for this caller."""
    from management_portal import permission_system
    from management_portal.permission_system.administrators import is_administrator

    editable = permission_system.permitted_ids(actor, "UpdateUser", "user_id",
                                               [str(user.get("username") or "") for user in users])
    account_admin = is_administrator(actor)
    return [{**user, "allows": {"UpdateUser": str(user.get("username") or "") in editable,
                               "UpdateUserStatus": account_admin,
                               "UpdateUserCategory": account_admin}} for user in users]
