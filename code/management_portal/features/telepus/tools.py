"""Web handlers for Telepus tools."""
from __future__ import annotations
from typing import Any
from management_portal.hatg.contracts import InstructionError
from management_portal.hatg.kernel import Invocation

OWNER = "web"


def _require_service_permission(inv: Invocation) -> None:
    from management_portal import permission_system

    if not permission_system.allows(inv.caller, inv.name, {}):
        raise InstructionError("instruction.forbidden", "无权执行此 Telepus 服务操作")


def get_telepus_status(inv: Invocation) -> dict[str, Any]:
    from management_portal.features.telepus.runtime import TelepusRuntime

    _require_service_permission(inv)
    return {"status": TelepusRuntime().status()}


def set_telepus_enabled(inv: Invocation) -> dict[str, Any]:
    from management_portal.features.telepus.runtime import TelepusRuntime

    _require_service_permission(inv)
    return {"status": TelepusRuntime().set_enabled(inv.argument("enabled"))}


def bind_telepus_contact(inv: Invocation) -> dict[str, Any]:
    from management_portal.features.telepus.watchboard import bind_contact

    return bind_contact(inv.argument("user_id"), inv.argument("id_token"), inv.argument("previous_id_token", ""))


def unbind_telepus_contact(inv: Invocation) -> dict[str, Any]:
    from management_portal.features.telepus.watchboard import unbind_contact

    result = unbind_contact(inv.argument("user_id"), inv.argument("id_token"))
    return {"user_id": result["username"], "telegram_user_id": result["telegram_user_id"], "removed": result["removed"]}


def weixin_binding(inv: Invocation) -> dict[str, Any]:
    from .weixin_binding import WeixinBinding
    binding = WeixinBinding()
    name = inv.name
    actor = binding.target(inv.caller, inv.argument("user_id", ""), require_active=name != "UnbindTelepusWeixin", instruction=name)
    if name == "StartTelepusWeixinBinding":
        result = binding.start(actor)
    elif name == "UnbindTelepusWeixin":
        result = binding.unbind(actor)
    else:
        result = binding.get(actor, inv.argument("session_id", ""), inv.argument("pin", ""))
    return {"binding": result}


def weixin_notifications(inv: Invocation) -> dict[str, Any]:
    from .notifications import settings
    changes = None
    if inv.name == 'UpdateTelepusWeixinNotifications':
        changes = {k: inv.argument(k) for k in ('mention', 'question', 'lineage_failure') if inv.argument(k) is not None}
    return {'preferences': settings(inv.caller, inv.argument('user_id', ''), changes)}


HANDLERS = {
    'GetTelepusWeixinNotifications': weixin_notifications,
    'UpdateTelepusWeixinNotifications': weixin_notifications,
    **{name: weixin_binding for name in ("StartTelepusWeixinBinding", "GetTelepusWeixinBinding",
                                       "SubmitTelepusWeixinPin", "UnbindTelepusWeixin")},
    "GetTelepusStatus": get_telepus_status,
    "SetTelepusEnabled": set_telepus_enabled,
    "BindTelepusContact": bind_telepus_contact,
    "UnbindTelepusContact": unbind_telepus_contact,
}


def version_of(inv: Invocation, object_id: str) -> Any:
    """The User record's version token: the access store's revision."""
    from management_portal.web.web_isa import _access

    if object_id == inv.argument("user_id"):
        return int(_access()._revision())
    return None
