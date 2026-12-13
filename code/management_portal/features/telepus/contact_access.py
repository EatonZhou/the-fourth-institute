"""Validate Portal contact identities for both channel bindings."""
from management_common.actor_identity import canonical_actor_id
from management_portal.permission_system.access import portal_access_control


def contact_user(username: str, *, require_active: bool = True) -> str:
    user = portal_access_control.get_portal_access_store().user(canonical_actor_id(username))
    allowed_statuses = {"active"} if require_active else {"active", "disabled"}
    if not user.get("configured") or user.get("status") not in allowed_statuses:
        raise ValueError("Portal 用户必须已存在" + ("且处于活动状态" if require_active else "") + "；请通过 CreateUser 创建账号")
    return user["username"]
